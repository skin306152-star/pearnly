"""引导卡导出测试共用的替身：`pearnly_core.exports.service`（行数、排后台、取文件）与引导记录那一行的读写。
行数默认 1（当场出）；``BIG`` 行 = 网页转后台的规则（12-22，六种引导导出同一条）。"""
import json
import sys
import types

import frappe

BIG = 1001


class Fake:
    def __init__(self):
        self.reset({})

    def reset(self, docs):
        self.docs, self.rows, self.jobs = docs, 1, {}

    def size(self, *_args, **_kwargs):
        return self.rows

    def enqueue(self, **job):
        name = f"JOB{len(self.jobs) + 1}"
        self.jobs[name] = {**job, "status": "queued", "error": ""}
        return name

    def work(self, name="JOB1"):
        """后台做完：照任务参数真调一次生成函数。"""
        job = self.jobs[name]
        args = json.loads(json.dumps(job["args"]))
        job["made"] = ((job["filename"], frappe.get_attr(job["step"])(args)) if "step" in job
                       else unpack(frappe.get_attr(job["build"])(**args), job["filename"]))
        job["status"] = "done"

    def read(self, name):
        return (*self.jobs[name]["made"], self.jobs[name]["content_type"])


def unpack(result, filename):
    return (result.get("filename") or filename, result.get("content")) if isinstance(result, dict) else (filename, result)


FAKE = Fake()


def install():
    service = types.ModuleType("pearnly_core.exports.service")
    service.__dict__.update(sync_rows=lambda: 1000, unpack=unpack, enqueue=FAKE.enqueue, read=FAKE.read,
                            status=lambda name: {"job": name, "status": FAKE.jobs[name]["status"], "error": FAKE.jobs[name]["error"]})
    package = types.ModuleType("pearnly_core.exports")
    package.service, package.__path__ = service, []
    package.stepped = types.ModuleType("pearnly_core.exports.stepped")
    package.stepped.enqueue = FAKE.enqueue
    sys.modules["pearnly_core.exports.stepped"] = package.stepped
    sys.modules["pearnly_core.exports"], sys.modules["pearnly_core.exports.service"] = package, service
    before = getattr(frappe.db, "get_value", None)

    def get_value(doctype, name, field=None, *args, **kwargs):
        if name in FAKE.docs and kwargs.get("for_update"):
            return FAKE.docs[name].get(field)
        return before(doctype, name, field, *args, **kwargs)

    frappe.db.get_value = get_value
    frappe.db.set_value = lambda doctype, name, field, value, **kwargs: FAKE.docs[name].update({field: value})


def goes_to_the_background(test, run, done, files, build, company=None):
    """超过 1000 行：确定只排后台、卡上等；做完后文件放进对话一次，之后再看不重放。``files`` = 放进对话的记录（列表）。"""
    doc = FAKE.docs[done["run"]]
    test.assertEqual((done["result"]["status"], done["result"]["wait"], files), ("queued", True, []))
    test.assertNotIn("files", done["result"])
    job, = FAKE.jobs.values()
    if company:
        test.assertEqual((job["args"]["build"], job["args"]["company"]), (build, company))   # 网页同一个生成函数、对话的公司
    else:
        test.assertEqual(job["build"], build)
    test.assertTrue(run.view(doc)["result"]["wait"])
    FAKE.work()
    shown = run.view(doc)["result"]
    test.assertFalse(shown.get("wait"))
    test.assertEqual(len(shown["files"]), 1)
    test.assertEqual(run.view(doc)["result"]["files"], shown["files"])
    test.assertEqual((len(files), len(FAKE.jobs)), (1, 1))
    return shown


__all__ = ["BIG", "FAKE", "goes_to_the_background", "install"]
