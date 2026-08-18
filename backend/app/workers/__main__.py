"""Worker process entry point placeholder.

The first long-running job will register an arq WorkerSettings class here.
Keeping this module importable makes the optional worker image fail clearly
only when a job implementation is intentionally enabled.
"""

if __name__ == "__main__":
    raise SystemExit("No background jobs are registered yet; use the API fixture mode.")
