"""Put the DLLs the Windows service needs beside the program that runs it.

The service is started by pythonservice.exe, which pywin32 copies into the
virtual environment's folder. It runs as LocalSystem, and LocalSystem cannot see
a Python installed under your own user folder (AppData) - so without python3X.dll
and pywin32's own DLLs sitting right beside it, pythonservice.exe cannot load at
all. Windows then reports nothing more useful than "the service did not respond
to the start or control request in a timely fashion", and no log is written,
because the failure happens before any of this app's code runs.

That is exactly how the first install failed on 3 October.

Run by install-service.bat. Safe to run again: it only copies, never deletes.
"""
import glob
import ntpath
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def sources(base_prefix, venv, version):
    """Every DLL pythonservice.exe needs, wherever it actually lives."""
    found = [os.path.join(base_prefix, "python%s.dll" % version),
             os.path.join(base_prefix, "python3.dll")]
    for root in (base_prefix, venv):
        found += glob.glob(os.path.join(root, "Lib", "site-packages",
                                        "pywin32_system32", "*.dll"))
    seen, unique = set(), []
    for path in found:
        name = os.path.basename(path).lower()
        if os.path.exists(path) and name not in seen:
            seen.add(name)
            unique.append(path)
    return unique


def missing(venv, version):
    """Names of the DLLs the service cannot run without that are not there."""
    required = ["python%s.dll" % version, "pywintypes%s.dll" % version]
    return [name for name in required if not os.path.exists(os.path.join(venv, name))]


def copy(base_prefix, venv, version):
    copied = []
    for path in sources(base_prefix, venv, version):
        destination = os.path.join(venv, os.path.basename(path))
        if os.path.abspath(path) != os.path.abspath(destination):
            shutil.copy2(path, destination)
        copied.append(os.path.basename(path))
    return copied


SERVICE_NAME = "SigenBillDashboard"


def service_environment(app_dir, base_prefix):
    """The environment the service has to be started with.

    The DLLs alone are not enough. Once Python loads, it still has to find
    pywin32 - which lives in this app's virtual environment - and the service
    program does not read the venv's settings file the way python.exe does. The
    second failure on 3 October was exactly that: "No module named
    'servicemanager'". So the paths are given to it outright.

    PYTHONHOME is set as well, so the standard library is found the same way
    whoever runs it. A Python installed for one user keeps some of its settings
    under that user's account, which the service's LocalSystem account cannot see.
    """
    # ntpath, not os.path: these end up in a Windows registry value, so they are
    # Windows paths wherever this runs. With os.path the test suite produced
    # "C:\app/.venv/..." on Linux and failed the Docker build on 3 October.
    packages = ntpath.join(app_dir, ".venv", "Lib", "site-packages")
    paths = [app_dir, packages,
             ntpath.join(packages, "win32"),
             ntpath.join(packages, "win32", "lib"),
             ntpath.join(packages, "Pythonwin")]
    return ["PYTHONHOME=" + base_prefix, "PYTHONPATH=" + ";".join(paths)]


def write_service_environment(entries, name=SERVICE_NAME):
    """Give these to this one service only - nothing else on the machine sees them."""
    import winreg
    path = r"SYSTEM\CurrentControlSet\Services" + "\\" + name
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Environment", 0, winreg.REG_MULTI_SZ, entries)


def main():
    venv = os.path.join(HERE, ".venv")
    if "--environment" in sys.argv:
        entries = service_environment(HERE, sys.base_prefix)
        write_service_environment(entries)
        for entry in entries:
            print("   " + entry)
        return 0

    version = "%d%d" % sys.version_info[:2]
    copied = copy(sys.base_prefix, venv, version)
    still_missing = missing(venv, version)
    if still_missing:
        print("   could not find: %s" % ", ".join(still_missing))
        return 1
    print("   copied %d files: %s" % (len(copied), ", ".join(copied)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
