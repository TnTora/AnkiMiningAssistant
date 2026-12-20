import logging
from pathlib import Path

logger_name = "app_logger"
formatter = logging.Formatter("%(asctime)s - %(levelname)s - %(message)s")


def setup_logger() -> None:
    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(formatter)

    logger.addHandler(ch)


def add_file_handler_to_logger(config_path: Path) -> None:
    logger = logging.getLogger(logger_name)

    log_path = config_path / "last_run.log"
    fh = logging.FileHandler(str(log_path), mode="w")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(formatter)

    logger.addHandler(fh)


def get_logger() -> logging.Logger:
    logger = logging.getLogger(logger_name)
    if not any(isinstance(x, logging.StreamHandler) for x in logger.handlers):
        setup_logger()
    return logger
