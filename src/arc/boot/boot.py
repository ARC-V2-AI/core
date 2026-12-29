import asyncio
import fcntl
import logging
import os

from arc.foundation.constants import ARC_DIR, ENV_LOADED, make_default_env
from arc.foundation.logger import setup_logging
from arc.pulse.pulse import Pulse
from arc.tray import start_tray, stop_tray


BOOT_LOCK_PATH = ARC_DIR / ".pulse.lock"


def _acquire_boot_lock() -> int:
    """Hold one process-wide lock for the lifetime of the Pulse supervisor."""
    ARC_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(BOOT_LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise RuntimeError("ARC Core is already running or starting; inspect arc status.") from exc
    return descriptor


async def main(autofix: bool = False) -> None:
    lock_descriptor = _acquire_boot_lock()
    pulse: Pulse | None = None
    tray_process = None
    try:
        _ = setup_logging()
        logger = logging.getLogger("boot")

        if not ENV_LOADED:
            logger.warning("ARC '.env' not found. Using default configuration.")
            if autofix:
                path = make_default_env()
                logger.info(f"Wrote default configuration to: {path}. Due to autofix.")

        pulse = Pulse(autofix)
        try:
            await pulse.startup()
            tray_process = start_tray()
            logger.info("Boot startup completed!")
            await pulse.supervise()
        except asyncio.CancelledError:
            logger.info("Shutdown requested")
    finally:
        try:
            if pulse is not None:
                await pulse.shutdown()
        finally:
            try:
                stop_tray(tray_process)
            finally:
                os.close(lock_descriptor)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
