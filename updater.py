import logging
import os
import re
import shutil
import sys
import glob
import platform
import tarfile
import zipfile
from subprocess import Popen
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler
from urllib.request import build_opener
import cgi
import pathlib


# Change working directory to updater.exe's directory.
# The if below determines whether the app is a script file or frozen exe.
if getattr(sys, 'frozen', False):
    running_updater_dir = os.path.dirname(sys.executable)
elif __file__:
    running_updater_dir = os.path.dirname(__file__)
os.chdir(running_updater_dir)


# Logging configuration: log to file and console.
LOG_FILE_NAME = 'updater.log'
logging.basicConfig(filename=LOG_FILE_NAME, encoding='utf-8', level=logging.DEBUG)
logging.getLogger().addHandler(logging.StreamHandler(sys.stdout))


# Characters that cannot appear in a file name on Windows.
INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def reject(message: str):
    # Everything in updater.log is the user's only diagnostic after the console closes.
    logging.error(message)
    raise ValueError(message)


class HttpsOnlyRedirectHandler(HTTPRedirectHandler):
    """Refuses redirects that would downgrade the download to a non-HTTPS URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlparse(newurl).scheme.lower() != 'https':
            reject(f'Refusing to follow redirect to non-HTTPS URL: {newurl}')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


opener = build_opener(HttpsOnlyRedirectHandler)


def archive_path_from(content_disposition: str | None):
    """Turns the server-provided download name into a path inside the updater folder.

    The value is attacker-controlled, so only its final component is kept and the
    result is checked to stay in the updater folder.
    """
    if not content_disposition:
        reject('Download response has no Content-Disposition header.')
    _, params = cgi.parse_header(content_disposition)
    requested_name = params.get('filename', '')
    # The header may use either separator style and may contain absolute paths.
    filename = os.path.basename(requested_name.replace('\\', '/'))
    filename = INVALID_FILENAME_CHARS.sub('_', filename).strip().strip('.')
    if not filename:
        reject(f'Unusable archive filename in Content-Disposition: {requested_name!r}')

    updater_dir = os.path.realpath(running_updater_dir)
    archive_path = os.path.realpath(os.path.join(updater_dir, filename))
    try:
        contained = os.path.commonpath([updater_dir, archive_path]) == updater_dir
    except ValueError:
        # Paths on different drives.
        contained = False
    if not contained:
        reject(f'Archive filename {filename!r} points outside the updater folder.')
    return archive_path


def download_archive(url: str):
    if urlparse(url).scheme.lower() != 'https':
        reject(f'Refusing to download converter archive over non-HTTPS URL: {url}')

    logging.info('Downloading archive from {0}...'.format(url))
    with opener.open(url) as remotefile:
        # Read the name from the same response that provides the body, so both match.
        archive_filename = archive_path_from(remotefile.headers.get('Content-Disposition'))
        expected_size = remotefile.headers.get('Content-Length')
        with open(archive_filename, 'wb') as archive_file:
            shutil.copyfileobj(remotefile, archive_file)

    actual_size = os.path.getsize(archive_filename)
    if expected_size is not None and actual_size != int(expected_size):
        reject(f'Downloaded archive is incomplete: expected {expected_size} bytes, got {actual_size}.')

    return archive_filename


def is_inside(root: str, path: str):
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        # Paths on different drives.
        return False


def member_path(root: str, member_name: str):
    """Resolves an archive member name against the extraction root, rejecting escapes."""
    name = member_name.replace('\\', '/')
    if name.startswith('/') or re.match(r'^[A-Za-z]:', name):
        reject(f'Archive member {member_name!r} uses an absolute path.')
    path = os.path.realpath(os.path.join(root, *name.split('/')))
    if not is_inside(root, path):
        reject(f'Archive member {member_name!r} would be extracted outside {root}.')
    return path


def verify_tar_members(archive_filename: str, root: str):
    with tarfile.open(archive_filename) as archive:
        for member in archive.getmembers():
            path = member_path(root, member.name)
            if member.isdev() or member.isfifo():
                reject(f'Archive member {member.name!r} is not a regular file, directory or link.')
            if member.issym():
                link_path = os.path.realpath(os.path.join(os.path.dirname(path), member.linkname))
                if not is_inside(root, link_path):
                    reject(f'Symlink {member.name!r} points outside {root}.')
            elif member.islnk():
                if not is_inside(root, member_path(root, member.linkname)):
                    reject(f'Hard link {member.name!r} points outside {root}.')


def verify_zip_members(archive_filename: str, root: str):
    with zipfile.ZipFile(archive_filename) as archive:
        for member_name in archive.namelist():
            member_path(root, member_name)


def verify_archive_members(archive_filename: str, target_directory: str):
    """Rejects archive members that would be written outside the target directory."""
    root = os.path.realpath(target_directory)
    if tarfile.is_tarfile(archive_filename):
        verify_tar_members(archive_filename, root)
    elif zipfile.is_zipfile(archive_filename):
        verify_zip_members(archive_filename, root)


def backup_config(backend_folder: str):
    logging.info('Backing up configuration...')
    config_backup_path = os.path.join(backend_folder, "configuration.txt")
    config_path = os.path.join('./../', config_backup_path)
    if os.path.exists(config_path):
        if not os.path.exists(backend_folder):
            os.makedirs(backend_folder)
        shutil.copyfile(config_path, config_backup_path)


def restore_config(backend_folder: str):
    logging.info('Restoring configuration...')
    config_backup_path = os.path.join(backend_folder, "configuration.txt")
    config_path = os.path.join('./../', config_backup_path)
    if os.path.exists(config_backup_path):
        shutil.copyfile(config_backup_path, config_path)


def clear_converter_folder():
    logging.info('Clearing converter folder...')

    paths = glob.glob('../*', recursive=False)
    path: str
    for path in paths:
        if os.path.isdir(path):
            # remove directory
            if os.path.samefile(path, running_updater_dir):
                # Don't remove running updater folder.
                continue
            shutil.rmtree(path, ignore_errors=True)
        else:
            # remove file
            try:
                absolute_path = pathlib.Path(os.path.abspath(path))
                absolute_path.unlink()
            except FileNotFoundError:
                pass
            except Exception as e:
                logging.warning(f"Failed to remove file: {e}")


def extract_archive(archive_filename: str):
    logging.info(f'Extracting archive {archive_filename}...')
    
    target_directory = os.path.abspath('../')
    verify_archive_members(archive_filename, target_directory)

    if tarfile.is_tarfile(archive_filename):
        try:
            # The "data" filter rejects absolute paths, ".." components and escaping links.
            shutil.unpack_archive(archive_filename, target_directory, filter='data')
        except TypeError:
            # Python < 3.11.4 has no extraction filters; verify_archive_members covered that.
            shutil.unpack_archive(archive_filename, target_directory)
    else:
        # zipfile accepts no extraction filter; verify_archive_members validated the members.
        shutil.unpack_archive(archive_filename, target_directory)


def open_frontend():
    os.chdir('../')

    # https://stackoverflow.com/a/13256908/10249243
    # set system/version dependent "start_new_session" analogs
    kwargs = {}

    if platform.system() == 'Windows':
        # http://msdn.microsoft.com/en-us/library/windows/desktop/ms684863%28v=vs.85%29.aspx
        DETACHED_PROCESS = 0x00000008
        kwargs.update(creationflags=DETACHED_PROCESS)
        Popen(["ConverterFrontend.exe"], close_fds=True, **kwargs)
    else:
        kwargs.update(start_new_session=True)
        Popen(["./ConverterFrontend"], close_fds=True, **kwargs)


# First argument: URL of converter release .zip to download
# Second argument: name of converter backend folder
if len(sys.argv) != 3:
    logging.error('Incorrect number of arguments! Should be 2.')
    sys.exit(1)

converterZipURL = sys.argv[1]
converterBackendFolder = sys.argv[2]
if not os.path.isdir(os.path.join('..', converterBackendFolder)):
    logging.error('Converter backend folder {0} does not exist!'.format(converterBackendFolder))
    sys.exit(2)

archive_filename = download_archive(converterZipURL)
backup_config(converterBackendFolder)
clear_converter_folder()
extract_archive(archive_filename)
restore_config(converterBackendFolder)
logging.info('Update completed successfully!')
open_frontend()
sys.exit(0)
