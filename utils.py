import os
import sys


def get_executable_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_abspath(relative_path: str) -> str:
    return os.path.join(get_executable_dir(), relative_path)


def ensure_path_exists(relative_path: str, is_folder: bool = False) -> None:
    parts = os.path.split(relative_path)
    current = get_executable_dir()

    for folder in parts[:-1]:
        current = os.path.join(current, folder)
        os.makedirs(current, exist_ok=True)

    target = os.path.join(current, parts[-1])
    if not os.path.exists(target):
        if is_folder:
            os.makedirs(target)
        else:
            open(target, "w").close()
