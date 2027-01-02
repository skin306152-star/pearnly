"""大表后台导入的共用部分（`pearnly_core.desk.sheet_import`，01-02）：做完、被拒、出错各写给页面什么，出错先标失败再收拾。

Run with Frappe installed. No Site, Redis or network: the cache, the queue and the database are replaced.
"""
import types
import unittest
from unittest import mock


class SheetImport(unittest.TestCase):
    def setUp(self):
        import frappe
        from pearnly_core.desk import sheet_import
        from pearnly_core.execution import language

        self.frappe, self.module, self.store, self.steps = frappe, sheet_import, {}, []
        cache = types.SimpleNamespace(get_value=lambda key, **_kw: self.store.get(key), set_value=lambda key, value, **_kw: self.store.update({key: value}))
        database = types.SimpleNamespace(commit=lambda: self.steps.append("commit"), rollback=lambda: self.steps.append("rollback"))
        for patch in (mock.patch.object(frappe, "cache", cache), mock.patch.object(frappe, "db", database), mock.patch.object(language, "settle"),
                      mock.patch.object(frappe, "session", types.SimpleNamespace(user="a@x")), mock.patch.object(sheet_import, "_", str),
                      mock.patch.object(frappe, "log_error", lambda **_kw: self.steps.append("logged")),
                      mock.patch.object(frappe, "local", types.SimpleNamespace(lang="th"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.queued = []
        with mock.patch.object(frappe, "generate_hash", return_value="job1"), \
                mock.patch.object(frappe, "enqueue", lambda method, **given: self.queued.append((method, given))):
            self.made = sheet_import.start("x.run", total=300, held={"name": "STC-1"}, file_url="/f")

    def held(self):
        return self.store[self.module.key("job1")]

    def test_it_is_queued_once_after_the_request_is_saved_and_can_be_asked_about(self):
        method, given = self.queued[0]
        self.assertEqual((self.made, method), ({"job": "job1", "total": 300}, "x.run"))
        self.assertTrue(given["enqueue_after_commit"] and given["job_id"] == self.module.key("job1") and given["lang"] == "th")
        self.assertEqual(self.module.state("job1"), {"status": "queued", "done": 0, "total": 300, "name": "STC-1"})

    def test_the_result_is_told_only_after_it_is_saved(self):
        def doing(progress):
            progress(200)
            self.steps.append(self.held()["done"])
            return {"created": 299}

        self.module.work("job1", "th", doing, title="t")
        self.assertEqual(self.steps, [200, "commit"])
        self.assertEqual(self.module.state("job1"), {"status": "done", "done": 300, "total": 300, "name": "STC-1", "created": 299})

    def test_a_refusal_is_told_in_its_own_words_and_a_fault_in_one_sentence(self):
        for error, said, steps in ((self.frappe.ValidationError("No such warehouse"), "No such warehouse", ["rollback", "failed"]),
                                   (KeyError("secret"), "Import failed", ["rollback", "logged", "commit", "failed"])):
            self.steps.clear()
            self.module.work("job1", "th", mock.Mock(side_effect=error), title="t", undo=lambda: self.steps.append(self.held()["status"]))
            self.assertEqual((self.held()["status"], self.held()["error"], self.steps), ("failed", said, steps))


if __name__ == "__main__":
    unittest.main()
