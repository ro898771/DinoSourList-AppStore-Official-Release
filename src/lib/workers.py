"""
Workers - Background worker classes for async operations
"""

import itertools
import os
import re
import sys
import shutil
import tempfile
import subprocess
import zipfile
import time
from pathlib import Path


def _lp(path):
    r"""Return a Windows long-path-safe string (\\?\ prefix) to bypass MAX_PATH (260 chars)."""
    if sys.platform != 'win32':
        return str(path)
    abs_path = os.path.abspath(str(path))
    if abs_path.startswith('\\\\'):
        return abs_path
    return '\\\\?\\' + abs_path
from concurrent.futures import ThreadPoolExecutor, as_completed
from PySide6.QtCore import QObject, Signal
from .boxlink_api import BoxLinkAPI


def _extract_zip_parallel(zip_path, target_folder, progress=None):
    """Extract *zip_path* into *target_folder* with several threads (port of the WPF Compiler's ExtractParallel).

    Flattens a single root folder (e.g. "v6.1.0.0/") like the old single-threaded code did. Every worker opens its
    own ZipFile (ZipFile is not thread safe); zlib and file writes release the GIL so threads genuinely overlap.
    All directories are created once up front. Long-path safe via _lp().
    """
    with zipfile.ZipFile(zip_path, 'r') as zf:
        infos = zf.infolist()

    roots = {i.filename.split('/')[0] for i in infos if '/' in i.filename}
    root = next(iter(roots)) if len(roots) == 1 else None
    if root and progress:
        progress(f"Extracting files from {root}...")

    target_folder = Path(target_folder)
    dirs = set()
    files = []          # (zip index, absolute target path)
    for idx, info in enumerate(infos):
        name = info.filename
        rel = name
        if root is not None:
            if name == root or name == root + '/' or not name.startswith(root + '/'):
                continue
            rel = name[len(root) + 1:]
            if not rel:
                continue
        parts = [p for p in rel.split('/') if p]
        if not parts or '..' in parts:       # zip-slip guard
            continue
        dest = target_folder.joinpath(*parts)
        if name.endswith('/'):
            dirs.add(dest)
        else:
            dirs.add(dest.parent)
            files.append((idx, dest))

    for d in dirs:
        os.makedirs(_lp(d), exist_ok=True)
    if not files:
        return

    workers = max(1, min(16, os.cpu_count() or 4, len(files)))
    errors = []
    counter = itertools.count(1)
    step = max(1, len(files) // 20)            # report about every 5 %

    def work(w):
        try:
            with zipfile.ZipFile(zip_path, 'r') as zf:
                zinfos = zf.infolist()
                for k in range(w, len(files), workers):
                    idx, dest = files[k]
                    lp_target = _lp(dest)
                    if os.path.exists(lp_target):          # overwrite
                        if os.path.isdir(lp_target):
                            shutil.rmtree(lp_target)
                        else:
                            try:
                                os.chmod(lp_target, 0o777)
                            except Exception:
                                pass
                            os.remove(lp_target)
                    with zf.open(zinfos[idx]) as src, open(lp_target, 'wb') as out:
                        shutil.copyfileobj(src, out, 256 * 1024)
                    n = next(counter)
                    if progress and (n % step == 0 or n == len(files)):
                        progress(f"📦 Installing... {n * 100 // len(files)}%  ({n} of {len(files)} files)")
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(work, range(workers)))
    if errors:
        raise errors[0]


def _scan_pool(task_count):
    """Thread-pool width for Box folder scans: wide when the persistent BoxFast helper serves them (one login, many
    simultaneous requests), the old cap of 10 when every call has to start BoxAutomate.exe."""
    return max(1, min(task_count, 32 if BoxLinkAPI.fast_available() else 10))


class WorkerSignals(QObject):
    """Signals for worker threads"""
    finished = Signal(object)  # Emits result data
    error = Signal(str)  # Emits error message


class RefreshWorker(QObject):
    """Worker for refresh operation"""
    finished = Signal(object)
    
    def __init__(self, api_func, config_path, record_file):
        super().__init__()
        self.api_func = api_func
        self.config_path = config_path
        self.record_file = record_file
    
    def _get_folder_contents_recursive(self, folder_id, depth=0, max_depth=3):
        """
        Recursively get folder contents with parallel sub-folder scanning.
        Each call creates its own BoxLinkAPI instance to be thread-safe.
        """
        if depth >= max_depth:
            return None
        
        try:
            api = BoxLinkAPI()
            success, data, error = api.list_folder_dict(folder_id)
            if not success or not data:
                return None
            
            # Collect sub-folders that need further scanning
            if 'items' in data:
                sub_folders = [
                    item for item in data['items']
                    if item.get('type') == 'folder' and item.get('id')
                ]
                
                if sub_folders:
                    # Fetch all sub-folder contents in parallel
                    max_workers = _scan_pool(len(sub_folders))
                    with ThreadPoolExecutor(max_workers=max_workers) as executor:
                        future_to_item = {
                            executor.submit(
                                self._get_folder_contents_recursive,
                                item['id'], depth + 1, max_depth
                            ): item
                            for item in sub_folders
                        }
                        for future, item in future_to_item.items():
                            try:
                                nested_contents = future.result()
                                if nested_contents:
                                    item['contents'] = nested_contents
                            except Exception:
                                pass
            
            return data
        except Exception:
            return None
    
    def run(self):
        """Run the refresh operation with parallel recursive folder listing"""
        try:
            api = BoxLinkAPI()
            
            # Get top-level folder info
            success, data, error = api.get_info_default_dict()
            
            if not success:
                self.finished.emit((False, None, error))
                return
            
            # Fetch all top-level folder contents in parallel
            if data and 'items' in data:
                top_level_folders = [
                    item for item in data['items']
                    if item.get('type') == 'folder' and item.get('id')
                ]
                
                if top_level_folders:
                    max_workers = _scan_pool(len(top_level_folders))
                    with ThreadPoolExecutor(max_workers=max_workers) as executor:
                        future_to_item = {
                            executor.submit(
                                self._get_folder_contents_recursive, item['id']
                            ): item
                            for item in top_level_folders
                        }
                        for future, item in future_to_item.items():
                            try:
                                contents = future.result()
                                if contents:
                                    item['contents'] = contents
                            except Exception:
                                pass
            
            self.finished.emit((success, data, error))
        except Exception as e:
            self.finished.emit((False, None, str(e)))


class SingleCardRefreshWorker(RefreshWorker):
    """Re-scan Box for a single software folder and return its fresh item data."""
    progress = Signal(str)

    def __init__(self, folder_id, folder_name, config_path, record_file):
        super().__init__(None, config_path, record_file)
        self.target_folder_id = folder_id
        self.target_folder_name = folder_name

    def run(self):
        try:
            self.progress.emit(f"Scanning Box for {self.target_folder_name}...")
            contents = self._get_folder_contents_recursive(self.target_folder_id)
            if not contents:
                self.finished.emit((False, None, f"Could not scan '{self.target_folder_name}' from Box"))
                return
            item = {
                'type': 'folder',
                'name': self.target_folder_name,
                'id': self.target_folder_id,
                'contents': contents,
            }
            self.finished.emit((True, item, None))
        except Exception as e:
            self.finished.emit((False, None, str(e)))


class TargetedRefreshWorker(RefreshWorker):
    """Re-scan Box for an explicit list of (folder_name, folder_id) folders
    only, instead of the whole drive. Backs "Refresh Select" (user-ticked
    apps) and "new apps only" (apps not yet in App_Store) in Refresh Setting.
    """
    progress = Signal(str)

    def __init__(self, targets, config_path, record_file):
        super().__init__(None, config_path, record_file)
        self.targets = list(targets)  # [(folder_name, folder_id), ...]

    def run(self):
        try:
            if not self.targets:
                self.finished.emit((True, {'items': []}, None))
                return

            items = []
            max_workers = _scan_pool(len(self.targets))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                future_to_target = {
                    executor.submit(self._get_folder_contents_recursive, folder_id): (folder_name, folder_id)
                    for folder_name, folder_id in self.targets
                }
                for future in as_completed(future_to_target):
                    folder_name, folder_id = future_to_target[future]
                    self.progress.emit(f"Scanning Box for {folder_name}...")
                    try:
                        contents = future.result()
                    except Exception:
                        contents = None
                    if contents:
                        items.append({
                            'type': 'folder',
                            'name': folder_name,
                            'id': folder_id,
                            'contents': contents,
                        })
                    else:
                        self.progress.emit(f"  ⚠ Could not scan '{folder_name}' from Box")

            self.finished.emit((True, {'items': items}, None))
        except Exception as e:
            self.finished.emit((False, None, str(e)))


class NewAppsScanWorker(QObject):
    """Lists Box's top-level folders and diffs against the App_Store folders
    already on disk, to find apps uploaded to Box that haven't been onboarded
    locally yet. Deliberately shallow (no recursive contents fetch) -- just
    enough to know which folders are new before doing the expensive part.
    """
    finished = Signal(object)  # (success, new_targets: list[(name, id)], error)

    def __init__(self, known_names):
        super().__init__()
        self.known_names = set(known_names)

    def run(self):
        try:
            api = BoxLinkAPI()
            success, data, error = api.get_info_default_dict()
            if not success:
                self.finished.emit((False, None, error))
                return

            new_targets = [
                (item['name'], item['id'])
                for item in (data or {}).get('items', [])
                if item.get('type') == 'folder' and item.get('id')
                and item.get('name') not in self.known_names
            ]
            self.finished.emit((True, new_targets, None))
        except Exception as e:
            self.finished.emit((False, None, str(e)))


class CheckWorker(QObject):
    """Worker for version check operation"""
    finished = Signal(object)
    
    def __init__(self, folder_name):
        super().__init__()
        self.folder_name = folder_name
    
    def run(self):
        """Run the version check"""
        from .folder_parser import check_version_is_latest
        try:
            success, is_latest, message, latest_version = check_version_is_latest(self.folder_name)
            self.finished.emit((success, is_latest, message, latest_version))
        except Exception as e:
            self.finished.emit((False, None, str(e), None))


class DownloadInstallWorker(QObject):
    """Worker for downloading and installing software from store"""
    finished = Signal(bool, str)  # (success, message)
    progress = Signal(str)  # Progress message
    installer_started = Signal(int, str)   # (process id, what it is doing): Windows Installer is working; the window can offer help
    installer_ended = Signal()

    def __init__(self, software_name, author_name, version, file_id, software_path):
        super().__init__()
        self.software_name = software_name
        self.author_name = author_name
        self.version = version
        self.file_id = file_id
        self.software_path = Path(software_path)
        self.install_skipped = False   # True when Flow.txt names an .msi that this version does not ship (plain .exe)

    def _get_execution_file(self, target_folder):
        """Return the execution target Path for the shortcut.

        Priority:
        1. [Execution] file= entry in App_Store/<name>-<author>/Flow.txt
        2. run.cmd in the extracted folder
        3. setup.cmd in the extracted folder
        Returns None if nothing suitable is found.
        """
        # Try Flow.txt in App_Store first
        app_store_path = self.software_path.parent / "App_Store"
        flow_txt = app_store_path / f"{self.software_name}-{self.author_name}" / "Flow.txt"

        if flow_txt.exists():
            try:
                current_section = None
                with open(flow_txt, 'r', encoding='utf-8') as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith('[') and line.endswith(']'):
                            current_section = line[1:-1].lower()
                            continue
                        if current_section == 'execution' and '=' in line:
                            key, _, value = line.partition('=')
                            if key.strip().lower() == 'file':
                                candidate = target_folder / value.strip()
                                if candidate.exists():
                                    return candidate
            except Exception as e:
                print(f"Warning: could not parse Flow.txt for shortcut target: {e}")

        # Fallbacks
        for name in ('run.cmd', 'setup.cmd'):
            candidate = target_folder / name
            if candidate.exists():
                return candidate

        return None

    def _create_shortcut(self, target_folder):
        """Create a .lnk shortcut in target_folder if one does not already exist.

        Reads the execution target from Flow.txt ([Execution] file=), falls back
        to run.cmd / setup.cmd.  Uses the first .ico file found as the icon.
        Skips creation silently if no execution file is found.
        """
        # Skip if a shortcut already exists (preserved from a previous install)
        existing_lnk = list(target_folder.glob("*.lnk"))
        if existing_lnk:
            return

        exec_file = self._get_execution_file(target_folder)
        if exec_file is None:
            self.progress.emit(
                f"  ⚠ No execution file found for {self.software_name} — shortcut not created"
            )
            return

        try:
            from win32com.client import Dispatch

            # Use the first .ico file in the folder as the icon
            ico_files = list(target_folder.glob("*.ico"))
            icon_location = str(ico_files[0]) if ico_files else str(exec_file)

            shortcut_path = target_folder / f"{target_folder.name}.lnk"

            shell = Dispatch("WScript.Shell")
            shortcut = shell.CreateShortcut(str(shortcut_path))
            shortcut.TargetPath = str(exec_file)
            shortcut.IconLocation = icon_location
            shortcut.WorkingDirectory = str(target_folder)
            shortcut.Save()

            self.progress.emit(
                f"  ✓ Created shortcut → {exec_file.name}"
            )
        except ImportError:
            self.progress.emit(
                "  ⚠ pywin32 not available — shortcut not created"
            )
        except Exception as e:
            self.progress.emit(
                f"  ⚠ Failed to create shortcut: {e}"
            )
    
    def _copy_icon(self, target_folder):
        """Copy the icon from App_Store into target_folder based on Flow.txt [Icon].

        Reads [Icon] Flag= and Name= from App_Store/<name>-<author>/Flow.txt.
        Skips silently if Flag=False, no Flow.txt, or icon file missing in App_Store.
        """
        app_store_dir = self.software_path.parent / "App_Store" / \
            f"{self.software_name}-{self.author_name}"
        flow_txt = app_store_dir / "Flow.txt"

        if not flow_txt.exists():
            return

        icon_flag = False
        icon_name = None
        current_section = None

        try:
            with open(flow_txt, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('[') and line.endswith(']'):
                        current_section = line[1:-1].lower()
                        continue
                    if current_section == 'icon' and '=' in line:
                        key, _, value = line.partition('=')
                        key = key.strip().lower()
                        value = value.strip()
                        if key == 'flag':
                            icon_flag = value.lower() == 'true'
                        elif key == 'name':
                            icon_name = value
        except Exception as e:
            self.progress.emit(f"  ⚠ Could not read Flow.txt for icon: {e}")
            return

        if not icon_flag or not icon_name:
            return

        icon_src = app_store_dir / icon_name
        if not icon_src.exists():
            self.progress.emit(
                f"  ⚠ Icon '{icon_name}' not found in App_Store — skipping copy"
            )
            return

        dest = target_folder / icon_name
        try:
            shutil.copy2(str(icon_src), str(dest))
            self.progress.emit(f"  ✓ Copied icon {icon_name} to {target_folder.name}")
        except Exception as e:
            self.progress.emit(f"  ⚠ Failed to copy icon: {e}")

    def _get_installation_info(self):
        """Read [Installation] section from App_Store Flow.txt.

        Returns:
            (auto: bool, install_filename: str or None)
            auto is True only when Auto=True is explicitly set.
        """
        app_store_path = self.software_path.parent / "App_Store"
        flow_txt = app_store_path / f"{self.software_name}-{self.author_name}" / "Flow.txt"

        auto = False
        install_filename = None

        if not flow_txt.exists():
            return auto, install_filename

        try:
            current_section = None
            with open(flow_txt, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith('[') and line.endswith(']'):
                        current_section = line[1:-1].lower()
                        continue
                    if current_section == 'installation' and '=' in line:
                        key, _, value = line.partition('=')
                        key = key.strip().lower()
                        value = value.strip()
                        if key == 'auto':
                            auto = value.lower() == 'true'
                        elif key == 'file':
                            install_filename = value
        except Exception as e:
            print(f"Warning: could not parse Flow.txt [Installation] for {self.software_name}: {e}")

        return auto, install_filename

    def _flow_section(self, section):
        """The key=value pairs (keys lower-cased) of one [section] of this software's App_Store Flow.txt."""
        flow_txt = self.software_path.parent / "App_Store" / f"{self.software_name}-{self.author_name}" / "Flow.txt"
        values, current = {}, None
        try:
            with open(flow_txt, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line.startswith('[') and line.endswith(']'):
                        current = line[1:-1].lower()
                    elif current == section and '=' in line:
                        key, _, value = line.partition('=')
                        values[key.strip().lower()] = value.strip()
        except OSError:
            pass
        return values

    def _uninstall_previous(self, existing_folder):
        """An .msi-installed program cannot be updated or downgraded by installing another version on top of it
        ("Another version of this product is already installed"): the old version must be uninstalled first.
        Returns None to go on, or an error message to stop (the user cancelled the uninstall).

        The OLD version's own .msi uninstalls it most reliably (it carries the product code that is installed). It must
        happen before the old folder is renamed/cleared. If that file is gone, [Delete] idname (winget) is the fallback.
        """
        install = self._flow_section('installation')
        name = install.get('file', '')
        flow_wants_msi = install.get('auto', '').lower() == 'true' and name.lower().endswith('.msi')

        # The OLD folder decides, not the new Flow.txt: an update may drop the .msi (the new version ships a plain .exe) and
        # Flow.txt may then no longer mention it, yet the previous version is still registered in Windows and must go first.
        old_msi = existing_folder / name if flow_wants_msi else None
        if old_msi is None or not old_msi.exists():
            try:
                found = sorted(existing_folder.glob("*.msi"))
            except OSError:
                found = []
            old_msi = found[0] if found else old_msi
        if not flow_wants_msi and not (old_msi and old_msi.exists()):
            return None                                   # not an MSI install (before or now): nothing to uninstall first
        self._wait_app_closed()                           # its files must not be in use while they are removed/replaced

        if old_msi and old_msi.exists():
            self.progress.emit(f"Uninstalling the previous version of {self.software_name} first (Windows Installer)...")
            code = self._run_installer(['msiexec', '/x', str(old_msi), '/passive', '/norestart'],
                                       f"Removing the previous version of {self.software_name}", max_wait=900)
            if code is None:
                return None                               # could not start / did not finish: the message is already shown
            if code in (0, 1605, 1641, 3010):             # done / was not installed / done + restart pending
                self.progress.emit("  ✓ Previous version uninstalled" if code != 1605 else "  ✓ No previous installation found")
                return None
            if code == 1602:
                return "Update cancelled: the previous version was not uninstalled."
            self.progress.emit(f"  ⚠ Uninstall finished with code {code} - continuing anyway")
            return None

        delete = self._flow_section('delete')
        idname = delete.get('idname')
        if delete.get('auto', '').lower() == 'true' and idname:
            self.progress.emit(f"Uninstalling the previous version of {self.software_name} first (winget)...")
            try:
                proc = subprocess.run(['winget', 'uninstall', idname, '--silent', '--accept-source-agreements'],
                                      capture_output=True, text=True, timeout=300, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.progress.emit("  ✓ Previous version uninstalled" if proc.returncode == 0
                                   else f"  ⚠ winget uninstall exited with code {proc.returncode} - continuing anyway")
            except Exception as e:
                self.progress.emit(f"  ⚠ winget uninstall failed: {e} - continuing anyway")
        return None

    # How long each stage of an .msi installation may take before the user is told what to look at (seconds).
    _MSI_NOTE_EVERY = 10         # "still waiting for the installer ..." message
    _MSI_RAISE_EVERY = 4         # try again to bring the installer's window to the front
    _MSI_MAX_WAIT = 1800         # stop waiting for an installer that has not finished after 30 minutes (it is left running)
    _BUSY_MAX_WAIT = 300         # how long to wait for another installation that holds Windows Installer

    _CLOSE_MAX_WAIT = 300        # how long to wait for the user to close the running application (seconds)

    def _running_pids(self):
        """Process ids of the application being installed, if it is running right now (found by the .exe name that
        Flow.txt [Execution] file= names). Empty when it is not an .exe or nothing is running."""
        exe = self._flow_section('execution').get('file', '')
        if not exe.lower().endswith('.exe'):
            return []
        try:
            out = subprocess.run(['tasklist', '/FI', f'IMAGENAME eq {exe}', '/FO', 'CSV', '/NH'], capture_output=True, text=True,
                                 timeout=15, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).stdout
        except Exception:
            return []
        pids = []
        for line in out.splitlines():
            parts = [c.strip('"') for c in line.split('","')]
            if len(parts) >= 2 and parts[0].strip('"').lower() == exe.lower() and parts[1].isdigit():
                pids.append(int(parts[1]))
        return pids

    def _wait_app_closed(self):
        """An installer cannot replace files that are in use. With the application still open, Windows Installer shows a
        "Files in use" window (often behind other windows) and just waits - the installation looks frozen. So ask for the
        application to be closed, and wait for that, instead of letting the installer find out."""
        t0 = time.monotonic()
        while self._running_pids() and time.monotonic() - t0 < self._CLOSE_MAX_WAIT:
            self.progress.emit(f"{self.software_name} is open - close it so the installation can replace its files... "
                               f"{int(time.monotonic() - t0)} s")
            time.sleep(self._MSI_NOTE_EVERY / 3)
        if self._running_pids():
            self.progress.emit(f"  ⚠ {self.software_name} is still open - continuing anyway; the installer may ask you to close it")

    def _run_installer(self, cmd, what, cwd=None, max_wait=None):
        """Run one msiexec and wait for it - never silently. The window is told (installer_started) so it can show a card
        with a "Show installer window" button; meanwhile the installer's window is raised, and the status bar says how long
        it has been and where to look. Returns the exit code, or None if it could not start or did not finish in time."""
        from . import msi_tools
        max_wait = max_wait or self._MSI_MAX_WAIT
        try:
            try:
                import ctypes
                ctypes.windll.user32.AllowSetForegroundWindow(-1)      # let the installer take the foreground
            except Exception:
                pass
            proc = subprocess.Popen(cmd, cwd=cwd)
        except Exception as e:
            self.progress.emit(f"  ⚠ Failed to start the installer: {e}")
            return None
        self.installer_started.emit(proc.pid, what)
        try:
            t0 = time.monotonic()
            last_note = last_raise = 0.0
            shown = False
            while proc.poll() is None:
                time.sleep(0.25)
                elapsed = time.monotonic() - t0
                if elapsed - last_raise >= self._MSI_RAISE_EVERY or (not shown and elapsed - last_raise >= 1.0):
                    last_raise = elapsed
                    if msi_tools.bring_installer_forward(proc.pid):
                        shown = True
                if elapsed - last_note >= self._MSI_NOTE_EVERY:
                    last_note = elapsed
                    hint = ("answer the installer window" if shown else
                            "its window may be behind other windows - use Show installer window, or check the taskbar for a "
                            "permission (UAC) prompt")
                    self.progress.emit(f"{what}... {int(elapsed)} s - {hint}")
                if elapsed > max_wait:
                    self.progress.emit(f"  ⚠ {what} has not finished after {int(elapsed // 60)} minutes - "
                                       f"it is still open, so complete or close it yourself.")
                    return None
            return proc.returncode
        finally:
            self.installer_ended.emit()

    def _wait_installer_free(self):
        """Windows Installer runs one installation at a time. If another one (Windows Update, Office, a previous setup that
        is still going ...) holds it, a new one just sits there with no window - so say so, and wait for it."""
        from . import msi_tools
        t0 = time.monotonic()
        while msi_tools.installer_busy() and time.monotonic() - t0 < self._BUSY_MAX_WAIT:
            self.progress.emit(f"Another installation is running (Windows Installer is busy) - waiting for it to finish... "
                               f"{int(time.monotonic() - t0)} s")
            time.sleep(self._MSI_NOTE_EVERY / 2)

    def _ensure_not_installed(self, msi_file):
        """The .msi of this application keeps the SAME ProductCode for every version. If a copy is still registered as installed
        (its old folder is gone, an earlier uninstall could not find its .msi, it was installed by hand ...), Windows does not
        install: it opens a Repair/Remove screen, or says a newer version exists, and waits for a click - that is the "loads
        for a very long time and does not move on". So remove whatever is registered, by product code (no .msi needed).
        Returns None to go on, or a message when the user cancelled the removal."""
        from . import msi_tools
        props = msi_tools.read_properties(msi_file)
        codes = msi_tools.installed_product_codes(props.get("ProductCode", ""), props.get("UpgradeCode", ""))
        name = props.get("ProductName") or self.software_name
        for code in codes:
            self._wait_installer_free()
            self.progress.emit(f"An earlier copy of {name} is still installed - removing it first (Windows Installer)...")
            # Remove it with Windows' own cached copy of ITS package (a valid source), not by bare product code: by code Windows
            # looks for the folder it was installed from, and if that is gone it opens a "Use source" box and waits forever.
            staged_dir = Path(tempfile.mkdtemp(prefix="msi_remove_"))
            staged = msi_tools.stage_removal_package(code, staged_dir)
            try:
                result = self._run_installer(['msiexec', '/x', str(staged) if staged else code, '/passive', '/norestart'],
                                             f"Removing the earlier copy of {name}", max_wait=900)
            finally:
                shutil.rmtree(staged_dir, ignore_errors=True)
            if result is None:
                continue                                  # could not start / did not finish: the message is already shown
            if result in (0, 1605, 1641, 3010):
                self.progress.emit("  ✓ Earlier copy removed")
            elif result == 1602:
                return "Installation cancelled: the earlier copy was not removed."
            elif result in (1706, 1612):
                return (f"The earlier copy of {name} is registered in Windows but its installation package can no longer be found "
                        f"(error {result}), so it cannot be removed - and installing over it would fail. Run Microsoft's "
                        f"'Program Install and Uninstall' troubleshooter to remove '{name}', then try again.")
            else:
                self.progress.emit(f"  ⚠ Removing the earlier copy finished with code {result} - continuing anyway")
        return None

    def _run_msi(self, install_file):
        """Install an .msi and WAIT for it, but never silently: the user is told what the installer needs and where its window is.

        No black console window (an .msi has nothing to show there). msiexec's own wizard is the only window; it is raised
        in case it opened behind the launcher, a log of the whole installation goes to Log_data/ for support, and every 10 s
        the status bar says how long it has been and what to look for."""
        name = self.software_name
        self._wait_app_closed()                           # it may have been opened again since the earlier step
        stop = self._ensure_not_installed(install_file)
        if stop:
            self.progress.emit(f"  ⚠ {stop}")
            return
        self._wait_installer_free()

        log = None
        log_dir = self.software_path.parent / "Log_data"
        try:
            log_dir.mkdir(exist_ok=True)
            log = log_dir / f"msi_{re.sub(r'[^A-Za-z0-9_.-]+', '_', name)}.log"
            cmd = ['msiexec', '/i', str(install_file), '/norestart', '/l*v', str(log)]
        except OSError:
            cmd = ['msiexec', '/i', str(install_file), '/norestart']
        self.progress.emit(f"Opening the {name} installer... complete its steps in the Setup window.")
        code = self._run_installer(cmd, f"Installing {name}", cwd=str(install_file.parent), max_wait=self._MSI_MAX_WAIT)
        if code is None:
            return                                        # could not start / did not finish: the message is already shown
        if code in (0, 1641, 3010):
            note = " (a restart is needed to finish)" if code in (1641, 3010) else ""
            self.progress.emit(f"  ✓ Installation of {name} completed successfully{note}")
        elif code == 1602:
            self.progress.emit(f"  ⚠ The {name} installation was cancelled")
        elif code == 1618:
            self.progress.emit(f"  ⚠ Another installation was running - the {name} installer could not start. Try again in a moment.")
        else:
            where = f" (details: Log_data/{log.name})" if log else ""
            self.progress.emit(f"  ⚠ Installation of {name} exited with code {code}{where}")

    def _run_installation(self, target_folder):
        """Run the installation script defined in Flow.txt [Installation] if Auto=True.

        Opens a visible terminal window so the user can watch the progress.
        Blocks until the script finishes before the caller continues to create
        the shortcut and refresh the dashboard.
        """
        auto, install_filename = self._get_installation_info()

        if not auto:
            return  # Auto install not requested — skip silently

        if not install_filename:
            self.progress.emit(
                "  ⚠ [Installation] Auto=True but no file= defined in Flow.txt — skipping"
            )
            return

        install_file = target_folder / install_filename

        if install_file.suffix.lower() == ".msi" and not install_file.exists():
            # This version ships no .msi (plain .exe + its config/dll files): nothing to install, it is used as-is and is
            # launched through [Execution] file=. The previous .msi version was already uninstalled in _uninstall_previous.
            self.install_skipped = True
            self.progress.emit(
                f"  ℹ No .msi in {target_folder.name} - this version runs as a plain .exe, no installation needed"
            )
            return

        if not install_file.exists():
            self.progress.emit(
                f"  ⚠ Installation file '{install_filename}' not found in {target_folder.name} — skipping"
            )
            return

        if install_file.suffix.lower() == ".msi":
            self._run_msi(install_file)            # its own, careful path: see _run_msi
            return

        self.progress.emit(
            f"Running installation: {install_filename} "
            f"(terminal window opened — waiting for completion...)"
        )

        try:
            # CREATE_NEW_CONSOLE opens a visible cmd window so the user can
            # watch the installation output in real time.
            # Use only the filename (not full path) so that cmd /c does not
            # trip on spaces in the folder path.  cwd= sets the directory,
            # so cmd finds the file in the current directory.
            proc = subprocess.Popen(
                ['cmd', '/c', install_filename],
                cwd=str(target_folder),
                creationflags=subprocess.CREATE_NEW_CONSOLE,
            )

            # Block until the installer exits — shortcut creation and dashboard
            # refresh happen only after this completes.
            proc.wait()

            if proc.returncode == 0:
                self.progress.emit(
                    f"  ✓ Installation of {self.software_name} completed successfully"
                )
            else:
                self.progress.emit(
                    f"  ⚠ Installation of {self.software_name} "
                    f"exited with code {proc.returncode}"
                )

        except Exception as e:
            self.progress.emit(f"  ⚠ Failed to start installation: {e}")

    def _on_bytes(self, done, total):
        """Live download progress (BoxFast reports bytes): same wording on the bottom status bar as the dashboards."""
        label = f"{self.software_name} {self.version}"
        if total > 0:
            self.progress.emit(f"⬇️ Downloading {label}... {done * 100 // total}%  ({done / 1048576:.1f} of {total / 1048576:.1f} MB)")
        else:
            self.progress.emit(f"⬇️ Downloading {label}... {done / 1048576:.1f} MB")

    def run(self):
        """Download, extract, and install software"""
        try:
            # Initialize API
            self.progress.emit(f"Initializing download for {self.software_name} {self.version}...")
            api = BoxLinkAPI()
            
            # Create temp directory and wipe any leftover files before downloading
            temp_dir = Path("temp_download")
            temp_dir.mkdir(exist_ok=True)
            for leftover in temp_dir.iterdir():
                try:
                    if leftover.is_file():
                        leftover.unlink()
                    elif leftover.is_dir():
                        shutil.rmtree(leftover)
                except Exception as e:
                    print(f"Warning: Could not remove leftover temp file {leftover}: {e}")

            # Download zip file
            self.progress.emit(f"⬇️ Downloading {self.software_name} {self.version}...")
            
            # Download to temp_download folder
            # BoxAutomate will save the file with its original name from Box
            success, data, error = api.download_dict(self.file_id, str(temp_dir), on_progress=self._on_bytes)
            
            if not success:
                self.finished.emit(False, f"Download failed: {error}")
                return
            
            # The file should be named v{num}.{num}.{num}.{num}.zip
            # Ensure version format is correct
            if not self.version.startswith('v'):
                zip_filename = f"v{self.version}.zip"
            else:
                zip_filename = f"{self.version}.zip"
            
            zip_path = temp_dir / zip_filename
            
            # Check if zip file exists
            if not zip_path.exists():
                # Try to find any .zip file in temp_download as fallback
                zip_files = list(temp_dir.glob("*.zip"))
                if zip_files:
                    zip_path = zip_files[0]  # Use the first zip file found
                else:
                    self.finished.emit(False, f"Downloaded file not found: {zip_filename}")
                    return
            
            # Find existing folder with same software name and author
            # Pattern: SoftwareName-V-*_A-AuthorName (note: hyphen before V)
            existing_folder = None
            
            for folder in self.software_path.iterdir():
                if folder.is_dir():
                    # Check if folder matches pattern: Name-V-version_A-Author
                    folder_parts = folder.name.split('-V-')
                    if len(folder_parts) == 2:
                        name_part = folder_parts[0]
                        version_author_part = folder_parts[1]
                        if name_part == self.software_name and f"_A-{self.author_name}" in version_author_part:
                            existing_folder = folder
                            break
            
            # MSI-installed software: the installed (old) version must be uninstalled before the new one goes in
            if existing_folder:
                cancelled = self._uninstall_previous(existing_folder)
                if cancelled:
                    self.finished.emit(False, cancelled)
                    return

            # Create new target folder name: Name-V-version_A-Author
            # Example: QuickMi2e-V-6.1.0.0_A-RoeyYee (hyphen before V)
            version_clean = self.version.replace('v', '')  # Remove 'v' prefix
            new_folder_name = f"{self.software_name}-V-{version_clean}_A-{self.author_name}"
            target_folder = self.software_path / new_folder_name
            
            # Extract zip file
            self.progress.emit(f"Extracting {self.software_name}...")
            
            # If existing folder found with different version, rename it
            if existing_folder and existing_folder != target_folder:
                self.progress.emit(f"Renaming existing folder from {existing_folder.name} to {new_folder_name}...")
                
                # If target folder already exists (shouldn't happen, but just in case), remove it
                if target_folder.exists():
                    shutil.rmtree(target_folder)
                
                # Rename existing folder to new version name
                existing_folder.rename(target_folder)
                
                # Remove all contents from the renamed folder (except protected env folders)
                self.progress.emit(f"Clearing old files...")
                protected_folders = {'myenv', 'venv', '.venv', 'env', '.env', 'node_modules', '.git'}

                for item in target_folder.iterdir():
                    if item.name.lower() in protected_folders:
                        continue
                    if item.is_file():
                        item.unlink()
                    elif item.is_dir():
                        shutil.rmtree(item)
            
            # If target folder doesn't exist yet, create it
            if not target_folder.exists():
                target_folder.mkdir(parents=True, exist_ok=True)
            
            # Extract zip contents to target folder
            self.progress.emit(f"Installing {self.software_name} {self.version}...")
            _extract_zip_parallel(zip_path, target_folder, self.progress.emit)
            
            # Clean up temp files
            self.progress.emit(f"Cleaning up...")
            
            # Try to delete zip file with retry logic
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    if zip_path.exists():
                        zip_path.unlink()
                    break
                except PermissionError:
                    if attempt < max_retries - 1:
                        time.sleep(1)  # Wait and retry
                    else:
                        # If still can't delete, just leave it (not critical)
                        print(f"Warning: Could not delete temp file {zip_path}")
            
            # Clean up temp directory if empty
            try:
                if temp_dir.exists() and not list(temp_dir.iterdir()):
                    temp_dir.rmdir()
            except:
                pass  # Ignore if can't remove temp dir

            # Copy icon from App_Store into the installed folder
            self.progress.emit(f"Copying icon for {self.software_name}...")
            self._copy_icon(target_folder)

            # Run auto-installation script if defined in Flow.txt [Installation]
            self._run_installation(target_folder)

            self.finished.emit(True, f"Successfully installed {self.software_name} {self.version}")
            
        except zipfile.BadZipFile as e:
            self.finished.emit(False, f"Invalid zip file for {self.software_name}: {str(e)}")
        except PermissionError as e:
            self.finished.emit(False, f"Permission denied: {str(e)}")
        except FileExistsError as e:
            self.finished.emit(False, f"File already exists: {str(e)}")
        except Exception as e:
            import traceback
            error_detail = traceback.format_exc()
            print(f"Installation error:\n{error_detail}")
            self.finished.emit(False, f"Installation failed: {str(e)}")


class DeleteWorker(QObject):
    """Delete a software folder in a background thread.

    After the Software_Downloaded folder is confirmed gone, also checks the
    App_Store Flow.txt for a [Delete] section -- if Auto=True, runs
    `winget uninstall <idname>` so a real Windows install (MSI/EXE via
    winget) gets cleaned up too, not just the local folder copy.

    Signals
    -------
    finished(success: bool, message: str)
        Emitted when deletion completes.  ``success`` is False on any error.
    progress(message: str)
        Emitted with intermediate status messages during deletion.
    """

    finished = Signal(bool, str)
    progress = Signal(str)

    def __init__(self, folder_path: str):
        super().__init__()
        self.folder_path = Path(folder_path)

    def _get_delete_info(self):
        """Read [Delete] section from App_Store Flow.txt.

        Returns:
            (auto: bool, idname: str or None)
            auto is True only when Auto=True is explicitly set.
        """
        from .folder_parser import parse_software_folder_name, format_software_name, get_author_raw

        parsed = parse_software_folder_name(self.folder_path.name)
        sw_name = format_software_name(parsed)
        author = get_author_raw(parsed)

        flow_txt = self.folder_path.parent.parent / "App_Store" / f"{sw_name}-{author}" / "Flow.txt"

        auto = False
        idname = None

        if not flow_txt.exists():
            return auto, idname

        try:
            current_section = None
            with open(flow_txt, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith('[') and line.endswith(']'):
                        current_section = line[1:-1].lower()
                        continue
                    if current_section == 'delete' and '=' in line:
                        key, _, value = line.partition('=')
                        key = key.strip().lower()
                        value = value.strip()
                        if key == 'auto':
                            auto = value.lower() == 'true'
                        elif key == 'idname':
                            idname = value
        except Exception as e:
            print(f"[DELETE] Could not parse Flow.txt [Delete] for {self.folder_path.name}: {e}")

        return auto, idname

    def _run_winget_uninstall(self, idname):
        """Uninstall *idname* via winget, blocking until it finishes.

        Best-effort -- the Software_Downloaded folder is already gone by the
        time this runs, so a missing/failed winget uninstall is logged and
        reported via progress, but never turns the overall delete into a
        failure.
        """
        self.progress.emit(f"Uninstalling '{idname}' via winget…")
        try:
            proc = subprocess.run(
                ["winget", "uninstall", idname, "--silent", "--accept-source-agreements"],
                capture_output=True, text=True, timeout=180, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            if proc.returncode == 0:
                self.progress.emit(f"  ✓ winget uninstall '{idname}' completed")
                print(f"[DELETE] winget uninstall '{idname}' succeeded")
            else:
                print(f"[DELETE] winget uninstall '{idname}' exited {proc.returncode}: {proc.stderr.strip()}")
                self.progress.emit(f"  ⚠ winget uninstall '{idname}' exited with code {proc.returncode}")
        except FileNotFoundError:
            print("[DELETE] winget not found on this system — skipped uninstall")
            self.progress.emit("  ⚠ winget not found — skipped uninstall")
        except subprocess.TimeoutExpired:
            print(f"[DELETE] winget uninstall '{idname}' timed out")
            self.progress.emit(f"  ⚠ winget uninstall '{idname}' timed out")
        except Exception as e:
            print(f"[DELETE] winget uninstall failed: {e}")
            self.progress.emit(f"  ⚠ winget uninstall failed: {e}")

    # ------------------------------------------------------------------
    def run(self):
        import stat

        folder = self.folder_path
        self.progress.emit(f"Scanning '{folder.name}' for deletion…")
        print(f"\n[DELETE] Starting background deletion: {folder}")

        if not folder.exists():
            self.finished.emit(False, f"Folder not found:\n{folder}")
            return

        def _force_remove(func, path, _exc_info):
            """Strip read-only flag then retry — handles .NET published files."""
            try:
                os.chmod(path, stat.S_IWRITE)
                func(path)
                print(f"[DELETE] Force-removed read-only: {path}")
            except Exception as inner:
                print(f"[DELETE] Still failed after chmod: {path} → {inner}")

        def _force_delete_windows(target: Path):
            """Last-resort: delegate to Windows 'rd /s /q' which bypasses most locks."""
            import subprocess, time
            print(f"[DELETE] Falling back to rd /s /q: {target}")
            subprocess.run(
                ["cmd", "/c", "rd", "/s", "/q", str(target)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            time.sleep(0.5)

        try:
            self.progress.emit(f"Deleting '{folder.name}'…")
            shutil.rmtree(str(folder), onerror=_force_remove)
            print(f"[DELETE] rmtree complete. Folder exists after: {folder.exists()}")

            # If rmtree left locked files behind, escalate to Windows rd /s /q
            if folder.exists():
                self.progress.emit(f"Some files locked — forcing deletion…")
                _force_delete_windows(folder)

            if folder.exists():
                raise OSError(
                    f"Folder still exists after forced deletion — files may be in use by another process."
                )

            # Software_Downloaded copy is gone -- now check whether this app
            # also needs a real Windows uninstall via winget (see [Delete] in
            # App_Store Flow.txt). Folder deletion has already succeeded at
            # this point regardless of what happens below.
            auto_uninstall, idname = self._get_delete_info()
            if auto_uninstall and idname:
                self._run_winget_uninstall(idname)

            self.finished.emit(True, folder.name)

        except PermissionError as e:
            print(f"[DELETE] PermissionError: {e}")
            self.finished.emit(
                False,
                f"Could not delete '{folder.name}':\n{e}\n\n"
                f"Make sure the software is not currently running.",
            )
        except Exception as e:
            print(f"[DELETE] Error: {e}")
            self.finished.emit(False, f"Could not delete '{folder.name}':\n{e}")
