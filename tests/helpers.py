"""Shared test base: temp cache DB + query helpers."""
import os
import tempfile
import unittest

from tl.cache import Cache


class TlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="tokenlens-test-")
        self.addCleanup(self.tmp.cleanup)
        self.cache = Cache(os.path.join(self.tmp.name, "cache.db"))
        self.addCleanup(self.cache.close)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def usage(self, agent=None):
        """usage rows as (sid, model, day, in, out, cr, cw, rsn, total, events)."""
        sql = ("SELECT session_id, model, day, input, output, cache_read,"
               " cache_write, reasoning, total, events FROM usage")
        params = ()
        if agent:
            sql += " WHERE agent=?"
            params = (agent,)
        sql += " ORDER BY session_id, model, day"
        return self.cache.con.execute(sql, params).fetchall()
