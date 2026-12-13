# Updater
Updater for PGCG (Paradox Game Converters Group) converters, written in Python.

Requires Python 3.11.4 or newer.

Needs to be put inside an "Updater" directory in the root converter directory.

Takes two parameters:
1) URL of converter release .zip to download, for example `"https://github.com/ParadoxGameConverters/ImperatorToCK3/releases/download/1.2.3/ImperatorToCK3.zip"`. Only HTTPS URLs are accepted; the update is aborted for any other scheme.
2) Name of converter backend folder, for example `"ImperatorToCK3"`

The release server must send a `Content-Disposition` header; only the last component of its filename is used, and the archive is always written inside the `Updater` directory. Archive members that would be extracted outside the converter directory are rejected.

Usage:
```
./Updater/updater.exe "https://github.com/ParadoxGameConverters/ImperatorToCK3/releases/download/1.2.3/ImperatorToCK3.zip" "ImperatorToCK3"
```

## Development

Run the security regression tests (offline, standard library only):

```
python -m unittest discover -s tests
```
