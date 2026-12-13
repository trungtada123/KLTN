"""SSI download entry point, accepts a private configuration path."""

if __name__ == "__main__":
    if __package__:
        from .ingest import entry
    else:
        from ingest import entry
    entry("download")
