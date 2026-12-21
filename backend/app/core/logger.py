
from pathlib import Path
import sys

from loguru import logger


logger.remove()
logger.add(sys.stdout, level="INFO")

log_path = Path("logs/novelforge.log")
try:
    log_path.parent.mkdir(parents=True, exist_ok=True)
except OSError as exc:
    # Console logging remains available in read-only deployments and test runs.
    logger.warning("File logging is unavailable at {}: {}", log_path, exc)
else:
    try:
        logger.add(
            str(log_path),
            rotation="10 MB",
            retention="30 days",
            level="INFO",
        )
    except OSError as exc:
        logger.warning("File logging is unavailable at {}: {}", log_path, exc)
