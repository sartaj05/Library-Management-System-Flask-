"""Safe filesystem helpers for private policy attachments."""

from pathlib import Path


def document_directory(config):
    configured = config.get("DOCUMENT_DIRECTORY")
    directory = Path(configured) if configured else Path(config["DATABASE"]).resolve().parent / "documents"
    directory.mkdir(parents=True, exist_ok=True)
    return directory.resolve()


def document_path(config, stored_filename):
    directory = document_directory(config)
    target = (directory / Path(stored_filename).name).resolve()
    if target.parent != directory or not target.is_file():
        raise FileNotFoundError(stored_filename)
    return target
