"""Dedicated pipeline worker process.

python -m app.worker                  # stream consumer + detector
python -m app.worker --consumers 4    # more consumer threads (scale out with more processes too)
python -m app.worker --no-detector    # consumers only
python -m app.worker --detector-only  # detector only
"""

import argparse
import signal
import threading
from types import FrameType

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.logging import configure_logging
from app.core.redis import get_redis
from app.runner import PipelineRunner


def main() -> None:
    parser = argparse.ArgumentParser(description="Log anomaly detector pipeline worker")
    parser.add_argument("--consumers", type=int, default=1)
    parser.add_argument("--no-detector", action="store_true")
    parser.add_argument("--detector-only", action="store_true")
    args = parser.parse_args()
    settings = get_settings()
    configure_logging(settings.log_level)
    runner = PipelineRunner(
        settings,
        get_sessionmaker(),
        get_redis(),
        consumers=0 if args.detector_only else max(1, args.consumers),
        detector=not args.no_detector,
    )
    done = threading.Event()

    def shutdown(_sig: int, _frame: FrameType | None) -> None:
        done.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    runner.start()
    done.wait()
    runner.stop()


if __name__ == "__main__":
    main()
