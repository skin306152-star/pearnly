#!/usr/bin/env python3
"""「今天」只从共用的一处取：检查脚本拦得住各种直接取容器时钟的写法，`pearnly_core.site_time` 按站点时区算。"""
import datetime as dt
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load("check_container_clock", "scripts/check-container-clock.py")
site_time = load("site_time_under_test", "apps/pearnly_core/pearnly_core/site_time/__init__.py")


class Gate(unittest.TestCase):
    def test_the_repository_passes(self):
        self.assertEqual(gate.scan(), [])

    def test_reading_the_container_clock_is_refused(self):
        for source in (
                "from datetime import date\ndate.today()", "import datetime\ndatetime.date.today()",
                "import datetime as dt\ndt.datetime.now()", "from datetime import datetime as when\nwhen.utcnow()",
                "from datetime import date\nfactory = date.today", "from datetime import datetime\nfactory = datetime.now",
                "from datetime import datetime\ndatetime.fromtimestamp(1)", "from datetime import date\ndate.fromtimestamp(1)",
                "import time\ntime.strftime('%Y')", "import time\ntime.localtime()",
                "from datetime import datetime\nfrom zoneinfo import ZoneInfo\ndatetime.now(ZoneInfo('Asia/Bangkok'))",
                "from datetime import datetime\ndatetime.now(tz=BANGKOK)",
                "from datetime import datetime, timezone\ndatetime.now(timezone.utc).date()",
                "from datetime import datetime, timedelta, timezone\ndatetime.now(timezone.utc) + timedelta(hours=7)",
                "today = _now().date()", "now = _now()\nday = now.date()", "day = ledger.now_utc().date()"):
            self.assertEqual(len(gate.findings(source)), 1, source)

    def test_utc_stamps_and_durations_are_not_refused(self):
        for source in (
                "from datetime import datetime, timezone\ndatetime.now(timezone.utc).replace(tzinfo=None)",
                "from datetime import datetime, timezone\ndatetime.now(tz=timezone.utc)",
                "from datetime import datetime\ndatetime.fromtimestamp(1, ZONE)", "import time\ntime.time() - time.monotonic()",
                "import time\ntime.strftime('%Y', time.gmtime(1))", "from pearnly_core import site_time\nsite_time.today()", "site_time.now().date()", "doc.creation.date()",
                "from datetime import datetime, timedelta, timezone\ndatetime.now(timezone.utc) + timedelta(hours=wait)"):
            self.assertEqual(gate.findings(source), [], source)

    def test_a_registration_that_no_longer_matches_fails(self):
        errors = gate.scan(allowed={**gate.ALLOWED, ("apps/gone.py", "x"): "没有了"})
        self.assertEqual(len(errors), 1)


class SiteTime(unittest.TestCase):
    def frozen(self, *utc, zone="Asia/Bangkok"):
        frappe = types.SimpleNamespace(get_system_settings=lambda key: {"time_zone": zone}[key])
        moment = dt.datetime(*utc, tzinfo=dt.timezone.utc)
        return mock.patch.dict(sys.modules, {"frappe": frappe}), mock.patch.object(site_time, "_utc_now", lambda: moment)

    def test_just_after_midnight_in_bangkok_it_is_already_the_new_day(self):
        site, clock = self.frozen(2026, 12, 23, 17, 30)
        with site, clock:
            self.assertEqual(site_time.today(), dt.date(2026, 12, 24))
            self.assertEqual(site_time.now(), dt.datetime(2026, 12, 24, 0, 30))

    def test_the_last_minute_of_the_day_and_after_seven(self):
        for utc, day in (((2026, 12, 23, 16, 59), 23), ((2026, 12, 23, 17, 0), 24), ((2026, 12, 24, 0, 0), 24)):
            site, clock = self.frozen(*utc)
            with site, clock:
                self.assertEqual(site_time.today(), dt.date(2026, 12, day), utc)

    def test_the_site_decides_and_a_site_without_a_zone_uses_the_default(self):
        site, clock = self.frozen(2026, 12, 23, 15, 30, zone="Asia/Tokyo")
        with site, clock:
            self.assertEqual(site_time.today(), dt.date(2026, 12, 24))
        site, clock = self.frozen(2026, 12, 23, 17, 30, zone=None)
        with site, clock:
            self.assertEqual(site_time.now(), dt.datetime(2026, 12, 24, 0, 30))

    def test_without_a_site_the_default_zone_is_the_one_tenants_are_opened_with(self):
        with mock.patch.dict(sys.modules, {"frappe": None}):
            self.assertEqual(site_time.zone().key, "Asia/Bangkok")
        source = (ROOT / "apps/pearnly_core/pearnly_core/provisioning.py").read_text(encoding="utf-8")
        self.assertIn(f'TENANT_DEFAULT_TIMEZONE = "{site_time.DEFAULT_TIMEZONE}"', source)

    def test_a_timestamp_becomes_site_time(self):
        site, _clock = self.frozen(2026, 12, 23, 17, 30)
        with site:
            self.assertEqual(site_time.at(dt.datetime(2026, 12, 24, 13, tzinfo=dt.timezone.utc).timestamp()),
                             dt.datetime(2026, 12, 24, 20, 0))


if __name__ == "__main__":
    unittest.main()
