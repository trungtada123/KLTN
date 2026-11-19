"""Own and restart one collector child; database lock handles multiple APIs."""

import asyncio
import logging
import os
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


async def supervise_market():
    directory = Path(__file__).resolve().parents[3] / ".runtime"
    directory.mkdir(parents=True, exist_ok=True)
    child = None
    try:
        while True:
            with (directory / "market-full.log").open("ab") as log:
                child = await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "app.workers",
                    "--market-full",
                    cwd=Path(__file__).resolve().parents[2],
                    env=dict(os.environ),
                    stdout=log,
                    stderr=log,
                )
                code = await child.wait()
                logger.warning("Market collector child exited (%s); supervising restart", code)
            await asyncio.sleep(15)
    finally:
        if child is not None and child.returncode is None:
            child.terminate()
            try:
                await asyncio.wait_for(child.wait(), timeout=25)
            except TimeoutError:
                child.kill()
                await child.wait()
