import logging
import time


class OncePerHour(logging.Filter):
    """One email an hour about the same line of code, so a broken page cannot fill an inbox."""

    def __init__(self):
        super().__init__()
        self.last = {}

    def filter(self, record):
        now, key = time.monotonic(), (record.pathname, record.lineno, record.exc_info is None)
        if record.exc_info and record.exc_info[2]:
            trace = record.exc_info[2]
            while trace.tb_next:
                trace = trace.tb_next
            key = (trace.tb_frame.f_code.co_filename, trace.tb_lineno)
        if now - self.last.get(key, -3600) < 3600:
            return False
        self.last[key] = now
        return True
