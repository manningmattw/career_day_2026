import logging


def pytest_configure():
    """Prevent all logging handlers except StreamHandler from logging"""
    logger = logging.getLogger("career_day")

    for handler in logger.handlers[:]:
        if not isinstance(handler, logging.StreamHandler):
            logger.removeHandler(handler)
