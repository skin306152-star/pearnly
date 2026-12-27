"""远程控制的三张表只经本域写（同 `cc_desktop.documents` 的做法）：原生读写、查询、分享一律拒绝。"""
from pearnly_core.cc_desktop import devices
from pearnly_core.cc_desktop import documents as channel_documents

BINDING = "Pearnly Remote Phone"
SESSION = "Pearnly Remote Session"
COMPUTER = "Pearnly Remote Computer"
DOCTYPES = (BINDING, SESSION, COMPUTER)

now = devices.now
new = channel_documents.new
persist = channel_documents.persist
remove = channel_documents.remove


def reject_share(doc, method=None):
    if doc.share_doctype in DOCTYPES:
        channel_documents.deny()
