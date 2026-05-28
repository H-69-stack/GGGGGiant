import os
import stat
import shutil
import zipfile


def remove_readonly(func, path, excinfo):
    """Modify file permissions and retry deletion."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def safe_rmtree(path):
    """Remove a directory tree, handling read-only files."""
    if os.path.exists(path):
        shutil.rmtree(path, onerror=remove_readonly)


def create_zip(source_dir, output_path):
    """Create a ZIP archive from a directory."""
    with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(source_dir):
            for file in files:
                file_path = os.path.join(root, file)
                arcname = os.path.relpath(file_path, source_dir)
                zf.write(file_path, arcname)
    return output_path


def ensure_dir(path):
    """Ensure a directory exists."""
    os.makedirs(path, exist_ok=True)
    return path
