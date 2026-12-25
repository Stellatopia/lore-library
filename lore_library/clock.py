"""The calendar day of the files of a library (LL-L2c-1).

Every date a library writes down is the day on the machine the service runs on, in its local time
zone: the lines of ``log.md``, the day a source is stored, the ``Last updated`` of an index. Git
stores the time of a commit in UTC all the same. Tests replace ``today`` with a fixed day.
"""

from datetime import datetime


def today():
    """The calendar day, by the local time zone of this machine."""
    return datetime.now().astimezone().date()
