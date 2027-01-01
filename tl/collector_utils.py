"""Shared accounting helpers with no scanner or desktop dependencies."""
import time

BATCH = 2000
PROGRESS_EVERY = 5000
UNKNOWN = "(unknown)"
# Transcript lines can be huge (attachments, scrollback). Read bounded chunks.
MAX_RECORD = 2 * 1024 * 1024


class SchemaError(Exception):
    """Source DB lacks the tables/columns TokenLens accounts from."""


class ScanStats:
    def __init__(self):
        self.rows = 0
        self.anomalies = {}
        self.notes = None

    def bump(self, name, n=1):
        self.anomalies[name] = self.anomalies.get(name, 0) + n

    @property
    def anomaly_text(self):
        return ", ".join(f"{k}={v}" for k, v in sorted(self.anomalies.items()))


def day_of(epoch, ms=False):
    """Local calendar day for an epoch timestamp (seconds, or millis if ms)."""
    if epoch is None:
        return time.strftime("%Y-%m-%d", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def hour_of(epoch, ms=False):
    """Local hour bucket 'YYYY-MM-DDTHH' for an epoch (seconds or millis).
    Same clock as day_of — buckets never straddle timezones."""
    if epoch is None:
        return time.strftime("%Y-%m-%dT%H", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%dT%H", time.localtime(ts))


def minute_of(epoch, ms=False):
    """Local minute bucket 'YYYY-MM-DDTHH:MM' for an epoch (seconds or
    millis). Same clock as hour_of — the actual last-60-minutes burn is a
    SUM over these buckets, never an extrapolation."""
    if epoch is None:
        return time.strftime("%Y-%m-%dT%H:%M", time.localtime())
    ts = float(epoch) / 1000.0 if ms else float(epoch)
    return time.strftime("%Y-%m-%dT%H:%M", time.localtime(ts))
