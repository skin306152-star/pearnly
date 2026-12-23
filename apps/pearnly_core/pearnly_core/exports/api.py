"""导出任务的原生接口：查状态（推送断线时轮询用）、下载本人生成好的文件；从 LINE 打开的网页另有取地址与凭地址下载（`exports.link`）。"""
import frappe

from pearnly_core.exports import service


@frappe.whitelist(methods=["GET"])
def status(job):
    return service.status(job)


@frappe.whitelist(methods=["GET"])
def download(job):
    return service.download(job)  # 大文件回分段响应，其余照旧放进原生下载响应（回 None）


@frappe.whitelist(methods=["GET"])
def link(job):
    from pearnly_core.exports import link as links

    return links.make(job)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def fetch():
    from pearnly_core.exports import link as links

    return links.fetch()
