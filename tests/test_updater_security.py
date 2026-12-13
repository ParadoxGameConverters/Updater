"""Offline regression tests for the updater's download and extraction hardening.

updater.py only runs when executed as a script (``if __name__ == '__main__'``),
so it can be imported here without downloading, deleting or exiting anything.
"""

import importlib.util
import io
import logging
import os
import shutil
import sys
import tarfile
import tempfile
import unittest
import uuid
import zipfile
from urllib.request import Request

UPDATER_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'updater.py')

_MODULE = None


def load_updater():
    """Imports updater.py as a module."""
    global _MODULE
    if _MODULE is None:
        spec = importlib.util.spec_from_file_location('updater_under_test', UPDATER_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULE = module
    return _MODULE


def write_tar(path, members):
    """members: iterable of (name, payload, kind), kind being file/dir/sym/lnk/fifo."""
    with tarfile.open(path, 'w') as archive:
        for name, payload, kind in members:
            info = tarfile.TarInfo(name)
            if kind == 'dir':
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            elif kind == 'sym':
                info.type = tarfile.SYMTYPE
                info.linkname = payload
                archive.addfile(info)
            elif kind == 'lnk':
                info.type = tarfile.LNKTYPE
                info.linkname = payload
                archive.addfile(info)
            elif kind == 'fifo':
                info.type = tarfile.FIFOTYPE
                archive.addfile(info)
            else:
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))


class UpdaterTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.updater = load_updater()

    def setUp(self):
        # sandbox/converter-root/Updater is the layout the updater expects.
        self.sandbox = tempfile.mkdtemp(prefix='updater-test-')
        self.addCleanup(shutil.rmtree, self.sandbox, ignore_errors=True)
        self.converter_root = os.path.join(self.sandbox, 'converter-root')
        self.updater_dir = os.path.join(self.converter_root, 'Updater')
        os.makedirs(self.updater_dir)

        self.original_updater_dir = self.updater.running_updater_dir
        self.updater.running_updater_dir = self.updater_dir
        self.addCleanup(self.restore_updater_dir)

        self.original_cwd = os.getcwd()
        os.chdir(self.updater_dir)
        self.addCleanup(os.chdir, self.original_cwd)

    def restore_updater_dir(self):
        self.updater.running_updater_dir = self.original_updater_dir

    def unique_name(self, suffix):
        return f'updater-test-{uuid.uuid4().hex}{suffix}'

    def assert_not_written(self, path):
        self.assertFalse(os.path.lexists(path), f'{path} should not have been created')

    def assert_path_inside_updater_dir(self, path):
        updater_dir = os.path.realpath(self.updater_dir)
        self.assertEqual(os.path.dirname(path), updater_dir)

    def verify(self, archive_path):
        self.updater.verify_archive_members(archive_path, os.path.abspath('../'))

    def extract(self, archive_path):
        """Runs the same order as main(): validate, then unpack."""
        self.verify(archive_path)
        self.updater.extract_archive(archive_path)


class ArchiveFilenameTests(UpdaterTestCase):
    def archive_path(self, content_disposition):
        return self.updater.archive_path_from(content_disposition)

    def test_benign_header_keeps_release_filename(self):
        path = self.archive_path('attachment; filename=ImperatorToCK3-linux-x64.tgz')

        self.assert_path_inside_updater_dir(path)
        self.assertEqual(os.path.basename(path), 'ImperatorToCK3-linux-x64.tgz')

    def test_backslash_traversal_is_stripped(self):
        path = self.archive_path('attachment; filename="..\\..\\escaped.txt"')

        self.assert_path_inside_updater_dir(path)
        self.assertEqual(os.path.basename(path), 'escaped.txt')

    def test_forward_slash_traversal_is_stripped(self):
        path = self.archive_path('attachment; filename="../../escaped.txt"')

        self.assert_path_inside_updater_dir(path)
        self.assertEqual(os.path.basename(path), 'escaped.txt')

    def test_absolute_path_is_stripped(self):
        absolute = os.path.join(self.sandbox, 'escaped.tar.gz')

        path = self.archive_path(f'attachment; filename="{absolute}"')

        self.assert_path_inside_updater_dir(path)
        self.assertEqual(os.path.basename(path), 'escaped.tar.gz')

    def test_dot_only_and_missing_filenames_are_rejected(self):
        for header in ('attachment; filename=".."',
                       'attachment; filename="."',
                       'attachment; filename=""',
                       'attachment',
                       None):
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    self.archive_path(header)

    def test_non_https_urls_are_rejected_before_connecting(self):
        for url in ('http://example.com/archive.tgz',
                    'ftp://example.com/archive.tgz',
                    'file:///tmp/archive.tgz'):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.updater.download_archive(url)


class FakeResponse:
    """Minimal urllib response stand-in: headers plus a body."""

    def __init__(self, headers, body):
        self.headers = headers
        self._body = body

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self._body)
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeOpener:
    def __init__(self, response):
        self.response = response

    def open(self, url):
        return self.response


class DownloadTests(UpdaterTestCase):
    def setUp(self):
        super().setUp()
        self.original_opener = self.updater.opener

    def download(self, headers, body):
        self.updater.opener = FakeOpener(FakeResponse(headers, body))
        self.addCleanup(self.restore_opener)
        return self.updater.download_archive('https://example.com/release.tgz')

    def restore_opener(self):
        self.updater.opener = self.original_opener

    def test_traversing_header_writes_inside_updater_dir(self):
        path = self.download({'Content-Disposition': 'attachment; filename="..\\..\\escaped.tgz"'}, b'payload')

        self.assert_path_inside_updater_dir(path)
        self.assertEqual(os.path.basename(path), 'escaped.tgz')
        self.assert_not_written(os.path.join(os.path.dirname(self.converter_root), 'escaped.tgz'))
        with open(path, 'rb') as archive_file:
            self.assertEqual(archive_file.read(), b'payload')

    def test_body_is_written_to_the_same_response_that_named_it(self):
        path = self.download({'Content-Disposition': 'attachment; filename=release.tgz',
                              'Content-Length': '7'}, b'payload')

        self.assertEqual(os.path.basename(path), 'release.tgz')
        with open(path, 'rb') as archive_file:
            self.assertEqual(archive_file.read(), b'payload')

    def test_truncated_download_is_rejected(self):
        with self.assertRaises(ValueError):
            self.download({'Content-Disposition': 'attachment; filename=release.tgz',
                           'Content-Length': '100'}, b'payload')

    def test_malformed_content_length_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            self.download({'Content-Disposition': 'attachment; filename=release.tgz',
                           'Content-Length': 'not-a-number'}, b'payload')

        self.assertIn('Content-Length', str(raised.exception))

    def test_missing_content_disposition_is_rejected(self):
        with self.assertRaises(ValueError):
            self.download({}, b'payload')

    def test_redirect_downgrade_is_rejected(self):
        handler = self.updater.HttpsOnlyRedirectHandler()

        with self.assertRaises(ValueError):
            handler.redirect_request(None, None, 302, '', {}, 'http://example.com/release.tgz')

    def test_redirect_to_https_is_followed(self):
        handler = self.updater.HttpsOnlyRedirectHandler()
        request = Request('https://example.com/release.tgz')

        redirected = handler.redirect_request(request, None, 302, '', {}, 'https://example.com/release.tgz')

        self.assertEqual(redirected.full_url, 'https://example.com/release.tgz')


class ExtractionTests(UpdaterTestCase):
    def test_benign_tar_is_extracted(self):
        archive = os.path.join(self.updater_dir, 'release.tgz')
        write_tar(archive, [('ImperatorToCK3', None, 'dir'),
                            ('ConverterFrontend', b'binary', 'file'),
                            ('ImperatorToCK3/configuration.txt', b'config', 'file')])

        self.extract(archive)

        self.assertTrue(os.path.isfile(os.path.join(self.converter_root, 'ConverterFrontend')))
        self.assertTrue(os.path.isfile(os.path.join(self.converter_root, 'ImperatorToCK3', 'configuration.txt')))

    def test_benign_zip_is_extracted(self):
        archive = os.path.join(self.updater_dir, 'release.zip')
        with zipfile.ZipFile(archive, 'w') as zip_file:
            zip_file.writestr('ConverterFrontend.exe', b'binary')
            zip_file.writestr('ImperatorToCK3/configuration.txt', b'config')

        self.extract(archive)

        self.assertTrue(os.path.isfile(os.path.join(self.converter_root, 'ConverterFrontend.exe')))
        self.assertTrue(os.path.isfile(os.path.join(self.converter_root, 'ImperatorToCK3', 'configuration.txt')))

    def test_tar_traversal_is_rejected_without_extracting_anything(self):
        escaped_name = self.unique_name('.txt')
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('../../' + escaped_name, b'pwned', 'file'),
                            ('ConverterFrontend', b'binary', 'file')])

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assert_not_written(os.path.join(self.sandbox, escaped_name))
        # Fail closed: the safe member next to the unsafe one must not be extracted either.
        self.assert_not_written(os.path.join(self.converter_root, 'ConverterFrontend'))

    def test_absolute_tar_member_is_rejected(self):
        target = os.path.join(self.sandbox, self.unique_name('.txt'))
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [(target, b'pwned', 'file')])

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assert_not_written(target)

    def test_tar_symlink_is_rejected(self):
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('escape_link', '../../..', 'sym')])

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assert_not_written(os.path.join(self.converter_root, 'escape_link'))

    def test_tar_hardlink_is_rejected(self):
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('hardlink', '../outside.txt', 'lnk')])

        with self.assertRaises(ValueError):
            self.extract(archive)

    def test_tar_symlink_chain_is_rejected(self):
        # d -> . and d/e -> .. each look contained on their own, but writing
        # d/e/<file> walks the chain and lands outside the converter root.
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('d', '.', 'sym'),
                            ('d/e', '..', 'sym'),
                            ('d/e/' + self.unique_name('.txt'), b'pwned', 'file')])

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assertEqual(os.listdir(self.converter_root), ['Updater'])

    def test_tar_special_file_is_rejected(self):
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('named_pipe', None, 'fifo')])

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assert_not_written(os.path.join(self.converter_root, 'named_pipe'))

    def test_zip_traversal_is_rejected_without_extracting_anything(self):
        escaped_name = self.unique_name('.txt')
        archive = os.path.join(self.updater_dir, 'release.zip')
        with zipfile.ZipFile(archive, 'w') as zip_file:
            zip_file.writestr('../../' + escaped_name, b'pwned')
            zip_file.writestr('ConverterFrontend.exe', b'binary')

        with self.assertRaises(ValueError):
            self.extract(archive)

        self.assert_not_written(os.path.join(self.sandbox, escaped_name))
        self.assert_not_written(os.path.join(self.converter_root, 'ConverterFrontend.exe'))

    def test_drive_qualified_zip_member_is_rejected(self):
        archive = os.path.join(self.updater_dir, 'release.zip')
        with zipfile.ZipFile(archive, 'w') as zip_file:
            zip_file.writestr('C:/' + self.unique_name('.txt'), b'pwned')

        with self.assertRaises(ValueError):
            self.extract(archive)

    def test_unknown_archive_format_is_rejected(self):
        archive = os.path.join(self.updater_dir, 'release.zip')
        with open(archive, 'wb') as archive_file:
            archive_file.write(b'not an archive')

        with self.assertRaises(ValueError):
            self.extract(archive)


class MainSequenceTests(UpdaterTestCase):
    def setUp(self):
        super().setUp()
        self.original_download_archive = self.updater.download_archive
        root_logger = logging.getLogger()
        self.original_handlers = list(root_logger.handlers)
        self.original_level = root_logger.level

    def tearDown(self):
        self.updater.download_archive = self.original_download_archive
        root_logger = logging.getLogger()
        root_logger.handlers = self.original_handlers
        root_logger.setLevel(self.original_level)
        super().tearDown()

    def run_main_with(self, archive_path):
        backend = 'ImperatorToCK3'
        backend_dir = os.path.join(self.converter_root, backend)
        os.makedirs(backend_dir)
        sentinel = os.path.join(backend_dir, 'configuration.txt')
        with open(sentinel, 'w', encoding='utf-8') as config_file:
            config_file.write('existing settings')

        self.updater.download_archive = lambda url: archive_path
        original_argv = sys.argv
        sys.argv = ['updater.py', 'https://example.com/release.tar', backend + '/']
        self.addCleanup(setattr, sys, 'argv', original_argv)

        with self.assertRaises(ValueError):
            self.updater.main()

        return sentinel

    def test_rejected_archive_does_not_clear_the_converter(self):
        archive = os.path.join(self.updater_dir, 'release.tar')
        write_tar(archive, [('../../' + self.unique_name('.txt'), b'pwned', 'file')])

        sentinel = self.run_main_with(archive)

        self.assertTrue(os.path.exists(sentinel),
                        'a rejected archive must not delete the existing installation')


if __name__ == '__main__':
    unittest.main()
