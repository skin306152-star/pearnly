"""Offline tests for the one-command production deployment: no Docker, GitHub, SSH or host changes.

deploy-run.sh (server side) must keep the manual order and every gate: revision, tooling sync and check,
products one at a time behind the 8 GB memory wait, foundation, readback; stop at the first failure.
deploy.sh (local driver) must refuse a commit whose flow cases are not green on GitHub (status flows, run against
the last staged commit or earlier), then chain build → stage → one SSH start → one long SSH attach, and stop with
guidance when a step fails. deploy-readback.sh must flag every readback item that is off.
"""
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

HERE = Path(__file__).parent
RUNNER = HERE / 'deploy-run.sh'
READBACK = HERE / 'deploy-readback.sh'
DRIVER = HERE / 'deploy.sh'
SHA = 'f' * 40
BASE = 'a' * 40   # 首父链上更早、有全套的提交（沿用用）
DIGEST = 'sha256:' + 'e' * 64
FLOWS_OK = 'success all flows; 1 flows; datasets new,old; 4/4 runs passed; 812s'
IMAGE = 'ghcr.io/skin306152-star/pearnly/frappe@' + DIGEST
OLD = 'b' * 40  # 生产此刻在跑的提交
TAG = 'release-20261031-1405'  # 已有的发布标记（--tag 用）


def stub(path, body):
    path.write_text('#!/usr/bin/env bash\n' + body)
    path.chmod(0o755)


class Runner(unittest.TestCase):
    def run_runner(self, revision=SHA, fail_product='', memory=(30000,), lock_pid=None, config_exit=0, surfaces_exit=0,
                   plan_exit=0, prune_exit=0, images_before=None, args=(), status_before=None, since_before=None, container_image=IMAGE,
                   docker_ps=0, inspect_rc=0, on_host=('erp', 'cowork', 'dms', 'billing'), before_unreadable=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, deploy, bin_dir = root / 'state', root / 'deploy', root / 'bin'
            for d in (state, deploy / 'scripts/production', bin_dir):
                d.mkdir(parents=True)
            trace = root / 'trace'
            # Server copy inside the "image": the runner itself plus fake activation / readback scripts.
            runner_copy = deploy / 'scripts/production/deploy-run.sh'
            runner_copy.write_text(RUNNER.read_text())
            for name in ('activate-product.sh', 'activate-foundation.sh', 'deploy-readback.sh', 'prune-old-images.sh'):
                (deploy / 'scripts/production' / name).write_text(
                    f'echo "{name} $*" >> "{trace}"\n'
                    f'[ "{name} $2" != "activate-product.sh {fail_product}" ] || {{ echo boom; exit 4; }}\n'
                    f'echo "done {name}"\n' + (f'exit {prune_exit}\n' if name.startswith('prune') else ''))
            # 新镜像预览本身另在生产机上跑（surfaces-plan.sh）；这里只看它在激活前、拿到新镜像、没跑成就停
            (deploy / 'scripts/production/surfaces-plan.sh').write_text(
                f'echo "surfaces-plan.sh $*" >> "{trace}"\n[ -n "$PEARNLY_PLAN_REQUIRED" ] || exit 1\n'
                f'[ {plan_exit} = 0 ] || {{ echo "PLAN-FAILED cowork: preview exited 2"; exit 1; }}\n'
                'echo "SUMMARY {}"\n')
            (deploy / 'scripts/production/check-deploy-image.py').write_text(
                f'import sys\nopen("{trace}", "a").write("check-deploy-image " + " ".join(sys.argv[1:]) + "\\n")\n')
            # 租户配置对比本身另有离线测试（test-check-tenant-config.py）；这里只看它在激活前跑、交给它镜像里的地图导出
            (deploy / 'scripts/production/check-tenant-config.py').write_text(
                f'import sys\nopen("{trace}", "a").write("check-tenant-config " + " ".join(sys.argv[1:]) + "\\n")\n'
                f'print("  BLOCK erp mrerp.pearnly.com pearnly_x" if {config_exit} else "  tenant config check passed")\n'
                f'sys.exit({config_exit})\n')
            stub(bin_dir / 'docker', f'echo "docker $*" >> "{trace}"\n'
                 f'if [ "$1 $2" = "image inspect" ]; then echo {revision}; fi\n'
                 f'if [ "$1" = inspect ]; then [ {inspect_rc} = 0 ] || exit 1; echo {container_image}; fi\n'
                 f'if [ "$1 $2" = "ps -a" ]; then [ {docker_ps} = 0 ] || exit 1; printf "%s\\n" {" ".join(f"pearnly-production-{p}-web-1" for p in on_host) or "other"}; fi\n'
                 # 站外 LINE 表面同步（surfaces 步骤）：按产品回一行 SUMMARY；surfaces_exit 非 0 时 cowork 那一步失败
                 'case "$*" in *pearnly_core.line_surfaces*) p=${@: -1}; echo "SUMMARY {\\"product\\": \\"$p\\"}";'
                 f' [ "$p" != cowork ] || exit {surfaces_exit} ;; esac\n')
            readings = root / 'memory'
            readings.write_text('\n'.join(str(m) for m in memory) + '\n')
            # free: hand out the next memory reading for each wait check; sampler calls also consume (harmless).
            stub(bin_dir / 'free', f'm=$(head -1 "{readings}"); [ $(wc -l < "{readings}") -gt 1 ] && sed -i.bak 1d "{readings}"\n'
                 'echo "              total        used        free      shared  buff/cache   available"\n'
                 'echo "Mem:          32000        2000       1000          0       1000       $m"\n')
            if status_before is not None:
                (state / f'deploy-{SHA[:8]}.status').write_text(status_before + '\n')
            if images_before is not None:
                (state / f'deploy-{SHA[:8]}.before').write_text(images_before + '\n')
            if before_unreadable:   # 在、但读不出
                (state / f'deploy-{SHA[:8]}.before').mkdir()
            if since_before is not None:
                (state / f'deploy-{SHA[:8]}.since').write_text(since_before + '\n')
            if lock_pid is not None:
                (state / 'deploy.lock').mkdir()
                (state / 'deploy.lock/pid').write_text(f'{lock_pid}\n')
            env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                       PEARNLY_STATE_DIR=str(state), PEARNLY_DEPLOY_ROOT=str(deploy),
                       PEARNLY_DEPLOY_MEM_WAIT_SECONDS='0')
            result = subprocess.run(['bash', str(runner_copy), IMAGE, SHA, *args], env=env, text=True,
                                    capture_output=True, timeout=60)
            short = SHA[:8]
            read = lambda p: p.read_text() if p.exists() else ''
            self.since = read(state / f'deploy-{short}.since').strip()
            return (result, read(trace).splitlines(), read(state / f'deploy-{short}.status').strip(),
                    read(state / f'deploy-{short}.log'), (state / 'deploy.lock').exists())

    def test_success_keeps_manual_order_and_every_gate(self):
        result, trace, status, log, locked = self.run_runner()
        self.assertEqual(result.returncode, 0, log)
        self.assertEqual(status, 'ok')
        self.assertTrue(next(l for l in trace if l.startswith('check-deploy-image')).endswith('/state/retired-tooling'),
                        'files of an earlier release are moved aside in the same step')
        steps = [line.split()[0] if not line.startswith('docker') else ' '.join(line.split()[:2]) for line in trace]
        self.assertEqual([s for s in steps if s not in ('docker rm', 'docker inspect')], [
            'docker ps', 'docker ps', 'docker image', 'docker create', 'docker cp', 'check-deploy-image', 'check-tenant-config',
            'surfaces-plan.sh',
            'activate-product.sh', 'activate-product.sh', 'activate-product.sh',
            'docker exec', 'docker exec', 'docker exec',
            'activate-foundation.sh', 'deploy-readback.sh', 'prune-old-images.sh'])
        products = [line.split()[2] for line in trace if line.startswith('activate-product.sh')]
        self.assertEqual(products, ['erp', 'cowork', 'dms'])
        surfaces = [line for line in trace if 'pearnly_core.line_surfaces' in line]
        self.assertEqual([line.split()[-1] for line in surfaces], ['erp', 'cowork', 'dms'])
        self.assertTrue(all(' sync --product ' in line and f'pearnly-production-{line.split()[-1]}-web-1' in line for line in surfaces))
        self.assertIn('DEPLOY DONE', log)
        self.assertFalse(locked, 'lock is released after the run')

    def test_old_images_go_last_keep_what_ran_before_and_never_fail_the_deployment(self):
        result, trace, status, log, _ = self.run_runner(container_image='ghcr.io/before@sha256:1', prune_exit=1)
        self.assertEqual((result.returncode, status), (0, 'ok'), log)
        self.assertEqual(trace[-1], 'prune-old-images.sh ghcr.io/before@sha256:1')
        self.assertLess(log.index('DEPLOY DONE'), log.index('WARNING old images'), 'the deployment is finished before the clean-up starts')
        _, trace, *_ = self.run_runner(container_image=IMAGE, images_before='ghcr.io/before@sha256:1')
        self.assertEqual(trace[-1], f'prune-old-images.sh ghcr.io/before@sha256:1 {IMAGE}', 'a full rerun keeps the image recorded first')
        for step in ([line for line in trace if line.startswith('docker rm')]):
            self.assertRegex(step, r'^docker rm -f?v ', 'a removed container must not leave its volumes behind')
        result, trace, status, log, _ = self.run_runner(fail_product='erp')
        self.assertFalse([line for line in trace if line.startswith('prune')])

    def test_images_that_cannot_be_read_stop_the_deployment_before_anything_changes(self):
        # D-250：读不出当成「没有在跑的」，部署完收旧镜像就会把退回要用的那份删掉
        for given in ({'docker_ps': 1}, {'inspect_rc': 1}, {'container_image': ''}, {'before_unreadable': True}):
            with self.subTest(given=given):
                result, trace, status, log, locked = self.run_runner(**given)
                self.assertEqual((result.returncode, status), (1, 'failed start'), log)
                self.assertIn('production is unchanged', log)
                self.assertFalse([l for l in trace if l.startswith(('docker cp', 'docker create', 'activate', 'prune'))])
                self.assertFalse(locked)
        result, trace, status, log, _ = self.run_runner(on_host=('erp',))   # 机器上确实没有的不算读不出
        self.assertEqual((result.returncode, status), (0, 'ok'), log)
        self.assertIn('pearnly-production-dms-web-1 is not on this host', log)

    def test_without_a_record_of_what_ran_before_no_old_image_is_removed(self):
        for given in ({'on_host': ()}, {'args': ('--from', 'readback'), 'status_before': 'failed readback', 'since_before': '1700000000'}):
            with self.subTest(given=given):
                result, trace, status, log, _ = self.run_runner(**given)
                self.assertEqual((result.returncode, status), (0, 'ok'), log)
                self.assertIn('old images were kept', log)
                self.assertFalse([l for l in trace if l.startswith('prune')])

    def test_preview_runs_with_the_new_image_and_its_failure_changes_nothing(self):
        result, trace, status, log, _ = self.run_runner()
        self.assertIn(f'surfaces-plan.sh {IMAGE}', trace)
        result, trace, status, log, locked = self.run_runner(plan_exit=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, 'failed plan')
        self.assertIn('PLAN-FAILED cowork', log)
        self.assertFalse([l for l in trace if l.startswith('activate') or 'line_surfaces' in l])
        self.assertFalse(locked)

    def test_surfaces_failure_stops_before_foundation(self):
        """12-03：一个产品失败，其余产品照样同步完（以前 ERP 一失败 Cowork / DMS 就不跑），再判定失败、停在基础层前。"""
        result, trace, status, log, locked = self.run_runner(surfaces_exit=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, 'failed surfaces')
        self.assertIn('LINE surfaces cowork exited 1', log)
        self.assertIn('LINE surfaces failed for: cowork', log)
        self.assertIn('line_surfaces restore --product cowork', log)
        surfaces = [line.split()[-1] for line in trace if 'pearnly_core.line_surfaces' in line]
        self.assertEqual(surfaces, ['erp', 'cowork', 'dms'])
        self.assertFalse([l for l in trace if l.startswith(('activate-foundation', 'deploy-readback'))])
        self.assertFalse(locked)

    def test_resume_from_surfaces_skips_activation_and_keeps_the_original_window(self):
        """12-02 那次停在富菜单后只能手写脚本续跑。--from 只接三个产品激活之后的那一步：不再对比配置、预览、激活。"""
        result, trace, status, log, locked = self.run_runner(args=('--from', 'surfaces'), status_before='failed surfaces',
                                                             since_before='1700000000')
        self.assertEqual(result.returncode, 0, log)
        self.assertEqual(status, 'ok')
        self.assertEqual(self.since, '1700000000')
        self.assertFalse([l for l in trace if l.startswith(('activate-product', 'check-tenant-config', 'surfaces-plan'))])
        self.assertEqual([l.split()[-1] for l in trace if 'pearnly_core.line_surfaces' in l], ['erp', 'cowork', 'dms'])
        self.assertTrue([l for l in trace if l.startswith('activate-foundation')])
        readback = next(l for l in trace if l.startswith('deploy-readback.sh'))
        self.assertTrue(readback.endswith(' 1700000000'), readback)
        self.assertTrue(any(l.startswith('check-deploy-image') for l in trace), 'tooling is still checked')
        self.assertFalse(locked)
        result, trace, status, log, _ = self.run_runner(args=('--from', 'readback'), status_before='failed readback',
                                                        since_before='1700000000')
        self.assertEqual((result.returncode, status), (0, 'ok'))
        self.assertFalse([l for l in trace if l.startswith('activate') or 'line_surfaces' in l])

    def test_resume_is_refused_without_touching_the_status(self):
        for args, before, image, why in (
                (('--from', 'surfaces'), 'failed erp', IMAGE, "needs this deployment's status to be 'failed surfaces'"),
                (('--from', 'surfaces'), 'failed surfaces', 'ghcr.io/old@sha256:' + '0' * 64, 'runs '),
                (('--from', 'foundation'), 'failed surfaces', IMAGE, "status to be 'failed foundation'")):
            with self.subTest(before=before, image=image):
                result, trace, status, log, locked = self.run_runner(args=args, status_before=before, since_before='1',
                                                                     container_image=image)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(status, before, 'the original failure stays so it can be resumed later')
                self.assertIn('RESUME REFUSED', log)
                self.assertIn(why, log)
                self.assertFalse([l for l in trace if l.startswith('activate') or 'line_surfaces' in l])
                self.assertFalse(locked)

    def test_resume_only_names_steps_after_activation(self):
        for args in (('--from', 'erp'), ('--from',), ('--to', 'surfaces')):
            with self.subTest(args):
                result, trace, status, log, _ = self.run_runner(args=args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(trace)

    def test_tenant_config_is_checked_with_the_image_map_before_activation(self):
        result, trace, status, log, _ = self.run_runner()
        check = next(line for line in trace if line.startswith('check-tenant-config'))
        self.assertTrue(check.endswith('/scripts/production/product-map.json'), check)
        result, trace, status, log, locked = self.run_runner(config_exit=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, 'failed config')
        self.assertIn('BLOCK erp mrerp.pearnly.com', log)
        self.assertFalse([l for l in trace if l.startswith('activate')])
        self.assertFalse(locked)

    def test_wrong_revision_stops_before_anything_changes(self):
        result, trace, status, log, _ = self.run_runner(revision='0' * 40)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, 'failed revision')
        self.assertFalse([l for l in trace if l.startswith(('docker cp', 'activate'))])

    def test_product_failure_stops_later_products(self):
        result, trace, status, log, locked = self.run_runner(fail_product='cowork')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(status, 'failed cowork')
        products = [line.split()[2] for line in trace if line.startswith('activate-product.sh')]
        self.assertEqual(products, ['erp', 'cowork'])
        self.assertFalse([l for l in trace if l.startswith(('activate-foundation', 'deploy-readback'))])
        self.assertIn('boom', log)
        self.assertFalse(locked)

    def test_waits_for_memory_before_each_product(self):
        # The sampler and the 'free before' line read memory too (at most 2 reads before the first wait check),
        # so hand out four low readings: the first wait check always sees one of them.
        result, trace, status, log, _ = self.run_runner(memory=(5000, 5000, 5000, 5000, 30000))
        self.assertEqual(status, 'ok', log)
        self.assertRegex(log, r'available \d+ MB < 8192, waiting')

    def test_memory_that_never_recovers_stops_before_activation(self):
        result, trace, status, log, _ = self.run_runner(memory=(4000,))
        self.assertEqual(status, 'failed erp')
        self.assertIn('memory did not recover', log)
        self.assertFalse([l for l in trace if l.startswith('activate')])

    def test_running_deployment_holds_the_lock(self):
        result, trace, status, log, locked = self.run_runner(lock_pid=os.getpid())
        self.assertEqual(result.returncode, 3)
        self.assertEqual(trace, [])
        self.assertTrue(locked, 'the other deployment keeps its lock')

    def test_stale_lock_is_taken_over(self):
        dead = subprocess.Popen(['true']); dead.wait()
        result, trace, status, log, _ = self.run_runner(lock_pid=dead.pid)
        self.assertEqual(status, 'ok', log)


class RunnerSelfCheck(unittest.TestCase):
    def test_uploaded_runner_differs_from_image_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state, deploy, bin_dir = root / 'state', root / 'deploy', root / 'bin'
            for d in (state, deploy / 'scripts/production', bin_dir):
                d.mkdir(parents=True)
            uploaded = state / 'deploy-run-ffffffff.sh'
            uploaded.write_text(RUNNER.read_text() + '# not the image copy\n')
            (deploy / 'scripts/production/deploy-run.sh').write_text(RUNNER.read_text())
            (deploy / 'scripts/production/check-deploy-image.py').write_text('')
            stub(bin_dir / 'docker', f'if [ "$1 $2" = "image inspect" ]; then echo {SHA}; fi\n')
            stub(bin_dir / 'free', 'echo "Mem: 1 1 1 1 1 30000"\n')
            env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                       PEARNLY_STATE_DIR=str(state), PEARNLY_DEPLOY_ROOT=str(deploy))
            result = subprocess.run(['bash', str(uploaded), IMAGE, SHA], env=env, text=True,
                                    capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 1)
            self.assertEqual((state / 'deploy-ffffffff.status').read_text().strip(), 'failed sync-tooling')
            self.assertIn('not the copy inside the image', (state / 'deploy-ffffffff.log').read_text())


class Readback(unittest.TestCase):
    def run_readback(self, containers=None, maintenance=0, errors=0, codes=None, record=IMAGE, rejected='NULL', browser='NULL',
                     browser_before=0, liff='2010411313-aaaa1111', liff_exit=0, liff_seen=None, entries_exit=0,
                     export=True, unmarked=(), bench_max=47185920, nginx_mib=45, upload_code=403, surfaces=None, broken='',
                     nginx_sites=('testcowork.pearnly.com', 'erpcowork.pearnly.com')):
        services = ('erp-web', 'erp-ocr-worker', 'cowork-web', 'dms-web')
        containers = containers or {**{f'pearnly-production-{s}-1': IMAGE for s in services},
                                    'pearnly-production-mariadb-1': 'mariadb:11', 'pearnly-production-billing-web-1': IMAGE}
        codes = codes or {}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bin_dir, deploy = root / 'bin', root / 'deploy'
            bin_dir.mkdir(); deploy.mkdir()
            (root / 'surfaces.json').write_text(json.dumps(surfaces or {}))
            # LIFF 检查本身另有离线测试（test-check-liff-endpoints.py）；这里换成假的，只看回读交给它什么、认不认它的结果。
            (deploy / 'scripts/production').mkdir(parents=True)
            (deploy / 'scripts/production/check-liff-endpoints.py').write_text(
                f'import sys\nopen("{root}/liff-stdin", "w").write(sys.stdin.read() + " ".join(sys.argv[1:]))\n'
                f'print("  fake liff check")\nsys.exit({liff_exit})\n')
            # 逐租户入口检查另有离线测试（test-check-tenant-entries.py）；这里看回读交给它地图导出、认不认它的结果
            (deploy / 'scripts/production/check-tenant-entries.py').write_text(
                f'import sys\nprint("  fake entries check " + " ".join(sys.argv[1:]))\nsys.exit({entries_exit})\n')
            if export:
                (deploy / 'scripts/production/product-map.json').write_text('{"version": 1, "config": {}, "rows": []}\n')
            (deploy / 'infrastructure/production').mkdir(parents=True)
            (deploy / 'infrastructure/production/compose.yml').write_text(
                'services:\n  mariadb:\n' + ''.join(f'  {s}:\n    profiles: [x]\n' for s in (*services, 'billing-web') if broken != 'compose'))
            for product in ('erp', 'cowork', 'dms'):
                (deploy / f'active-image-{product}.json').write_text(json.dumps([record]) + '\n')
            (root / 'containers.json').write_text(json.dumps(containers))
            (root / 'unmarked.json').write_text(json.dumps(list(unmarked)))  # 这几个容器没有 PEARNLY_DEPLOYMENT=production
            stub(bin_dir / 'docker', f'''python3 - "$@" <<'EOF'
import json, sys
args = sys.argv[1:]
containers = json.load(open("{root}/containers.json"))
if "{broken}" in {{"ps": ["ps"] * (args[0] == "ps"), "image": ["image"] * (args[0] == "inspect" and "Config.Image" in args[2]),
                "zone": ["zone"] * ("time_zone" in args[-1])}}.get("{broken}", []):
    sys.exit(1)
if args[0] == "ps":
    print("\\n".join(list(containers) + ["pearnly-maintenance-erp"]))
elif args[0] == "inspect" and "Config.Image" in args[2]:
    print(containers[args[3]])
elif args[0] == "inspect":
    unmarked = json.load(open("{root}/unmarked.json"))
    print("PATH=/usr/bin\\nFRAPPE_BACKGROUND_WORKERS_NOFORK=1" + ("" if args[-1] in unmarked else "\\nPEARNLY_DEPLOYMENT=production"))
elif args[0] == "exec" and "pearnly_core.line_surfaces" in args:
    drift = json.load(open("{root}/surfaces.json"))
    print('SUMMARY ' + json.dumps({{"drift": drift.get(args[-1], []), "failed": {{}}}}))
    sys.exit(1 if drift.get(args[-1]) else 0)
elif args[0] == "exec" and "python3" in args:
    product = args[3].split("-")[2]
    print(f"site-a-{{product}}.pearnly.com {maintenance} {liff}\\nsite-b-{{product}}.pearnly.com 0 -")
elif args[0] == "exec" and "UPLOAD_MAX_BYTES" in args[-1]:
    print("" if "{broken}" == "limits" else "46137344 47185920 {bench_max}")
elif args[0] == "exec" and "time_zone" in args[-1]:
    print("Asia/Bangkok")
elif args[0] == "exec" and "sum(method" in args[-1]:
    open("{root}/count.sql", "w").write(args[-1])
    print("{errors} {rejected} {browser} {browser_before}")
elif args[0] == "exec":
    print("2026-10-28 10:00:00 Traceback sample")
elif args[0] == "stats":
    print("pearnly-production-mariadb-1 873MiB / 8GiB")
EOF
''')
            stub(bin_dir / 'curl', f'''url="${{@: -1}}"
case "$url" in {''.join(f'{u}) printf {c} ;; ' for u, c in codes.items())}*assistant.api.upload) printf {upload_code} ;; *) printf 200 ;; esac
''')
            nginx = root / 'nginx'
            nginx.mkdir()
            for site in nginx_sites:
                (nginx / f'pearnly-tenant-{site}.conf').write_text(f'server {{ client_max_body_size {nginx_mib}m; }}\n')
            state = root / 'state'
            state.mkdir()
            env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}', PEARNLY_DEPLOY_ROOT=str(deploy),
                       PEARNLY_DEPLOY_PING_WAIT_SECONDS='0', PEARNLY_STATE_DIR=str(state), PEARNLY_NGINX_CONF_DIR=str(nginx) + ('/missing' if broken == 'nginx' else ''))
            result = subprocess.run(['bash', str(READBACK), IMAGE, '1761600000'], env=env, text=True,
                                    capture_output=True, timeout=60)
            marker = state / 'last-readback-ok'
            result.count_sql = (root / 'count.sql').read_text() if (root / 'count.sql').exists() else ''
            result.readback_ok = marker.read_text().strip() if marker.exists() else ''
            if liff_seen is not None:
                seen = root / 'liff-stdin'
                liff_seen.append(seen.read_text() if seen.exists() else None)
            return result

    def test_every_upload_layer_takes_one_file_of_the_upload_limit(self):
        # 11-10 压测：Frappe 没配 max_file_size 只收 25MB，CC 一份 27.7MB 的 50 页扫描件被回 413
        clean = self.run_readback()
        self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
        self.assertIn('testcowork.pearnly.com upload of 46137344 bytes as a guest: HTTP 403', clean.stdout)
        self.assertNotIn('erpcowork.pearnly.com upload of', clean.stdout, '正式租户不探')
        for kwargs, said in (({'bench_max': 0}, 'bench max_file_size=0, expected 47185920'),
                             ({'nginx_mib': 41}, 'pearnly-tenant-erpcowork.pearnly.com.conf client_max_body_size 41m < 45m'),
                             ({'upload_code': 413}, 'testcowork.pearnly.com refused a 46137344-byte upload body with HTTP 413')):
            result = self.run_readback(**kwargs)
            self.assertEqual(result.returncode, 1, kwargs)
            self.assertIn(said, result.stdout + result.stderr)

    def test_what_cannot_be_read_is_a_problem_not_a_pass(self):
        # D-250：清单读不出时下面几项一个都没查，以前照样算通过
        no_worker = {'pearnly-production-erp-web-1': IMAGE}
        for given, said in (({'broken': 'ps'}, 'cannot list the containers'), ({'broken': 'image'}, 'pearnly-production-erp-web-1: cannot read its image'),
                            ({'containers': {'someone-else-1': IMAGE}}, 'no pearnly-production containers found'),
                            ({'containers': no_worker}, 'no ocr-worker containers found'),
                            ({'containers': no_worker}, 'pearnly-production-cowork-web-1 is not running'), ({'containers': no_worker}, 'pearnly-production-billing-web-1 is not running'),
                            ({'broken': 'compose'}, 'cannot read the services'),
                            ({'broken': 'zone'}, 'site-a-erp.pearnly.com: cannot read its time zone'),
                            ({'broken': 'limits'}, 'pearnly-production-erp-web-1: upload limits are unreadable'),
                            ({'broken': 'nginx'}, 'cannot read '), ({'nginx_sites': ()}, 'no tenant nginx configuration')):
            with self.subTest(given=given):
                result = self.run_readback(**given)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('PROBLEM ' + said, result.stdout)
                self.assertEqual(result.readback_ok, '')
        # 测试租户都切在测试机上：读到了、确实没有，写明没探，不算问题
        result = self.run_readback(nginx_sites=('erpcowork.pearnly.com',))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('no test tenant is served by this host', result.stdout)

    def test_clean_readback_passes(self):
        result = self.run_readback()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.readback_ok, r'^\d{10}$')   # 回读通过记下时间（部署前列出之后手工动过的容器）
        self.assertEqual(self.run_readback(errors=3).readback_ok, '')
        self.assertIn('Readback passed.', result.stdout)
        self.assertIn('873MiB', result.stdout)
        self.assertIn('pearnly-maintenance-erp', result.stdout)

    def test_line_surfaces_that_differ_from_the_release_are_a_problem(self):
        clean = self.run_readback()
        self.assertEqual(len([l for l in clean.stdout.splitlines() if l.startswith('  ') and '"drift": []' in l]), 3)
        result = self.run_readback(surfaces={'cowork': ['erpcowork.pearnly.com rich_menu']})
        self.assertEqual(result.returncode, 1)
        self.assertIn('PROBLEM LINE surfaces cowork differ from this release', result.stdout)
        self.assertNotIn('PROBLEM LINE surfaces erp', result.stdout)

    def test_every_frappe_container_is_checked_for_the_deployment_mark(self):
        result = self.run_readback()
        self.assertIn('  5 containers checked', result.stdout)   # 四个 web、一个 ocr-worker；数据库不算
        missing = self.run_readback(unmarked=('pearnly-production-billing-web-1',))
        self.assertIn('PROBLEM pearnly-production-billing-web-1 has no PEARNLY_DEPLOYMENT=production', missing.stdout)

    def test_scheduler_rejected_in_maintenance_is_listed_not_a_problem(self):
        result = self.run_readback(errors='NULL', rejected=4)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('rejected_in_maintenance=4', result.stdout)

    def test_what_a_closed_site_logs_by_itself_is_told_apart_from_new_errors(self):
        # D-251 以后每个站都真的进维护：被挡的网页请求（SessionStopped）也会记进 Error Log，算成新报错就每次都停在回读
        sql = self.run_readback().count_sql
        rows = [('new.py ValueError: x', 'A'), ("InReadOnlyMode: Scheduled jobs can't run in maintenance mode.", 'B'),
                ('frappe.exceptions.SessionStopped: Session Stopped', 'C'), ('TypeError', 'Browser error: x')]
        db = sqlite3.connect(':memory:')
        db.execute('create table `tabError Log` (error text, method text, creation text)')
        db.executemany("insert into `tabError Log` values (?, ?, '2999-01-01 00:00:00')", rows)
        counted = db.execute(re.sub(r",\s*\(select count.*?\) *\n", "\n", sql, flags=re.S)).fetchone()
        self.assertEqual(counted, (2, 2, 1), sql)

    def test_browser_error_reports_are_listed_per_tenant(self):
        result = self.run_readback(errors=2, browser=2, browser_before=5)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('browser_errors_since=2 browser_errors_24h_before=5', result.stdout)
        clean = self.run_readback(browser_before=5)
        self.assertEqual(clean.returncode, 0, clean.stdout)
        self.assertIn('site-a-erp.pearnly.com maintenance=0 errors_since=0 rejected_in_maintenance=0 browser_errors_since=0', clean.stdout)

    def test_must_verify_entries_run_after_the_liff_check_with_the_image_map(self):
        result = self.run_readback()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('-- product map: must-verify entries on every formal tenant', result.stdout)
        self.assertRegex(result.stdout, r'fake entries check --map \S+/scripts/production/product-map.json')
        self.assertLess(result.stdout.index('fake liff check'), result.stdout.index('fake entries check'))

    def test_liff_check_gets_every_site_with_a_liff_and_its_product(self):
        seen = []
        result = self.run_readback(liff_seen=seen)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('-- LINE: LIFF endpoints and entries', result.stdout)
        self.assertEqual(seen, ['erp site-a-erp.pearnly.com 2010411313-aaaa1111\n'
                                'cowork site-a-cowork.pearnly.com 2010411313-aaaa1111\n'
                                'dms site-a-dms.pearnly.com 2010411313-aaaa1111\n--stdin'])

    def test_each_problem_is_flagged(self):
        cases = {
            'old image': dict(containers={'pearnly-production-dms-web-1': 'ghcr.io/skin306152-star/pearnly/frappe@sha256:' + '1' * 64}),
            'record': dict(record='ghcr.io/skin306152-star/pearnly/frappe@sha256:' + '2' * 64),
            'maintenance': dict(maintenance=1),
            'errors': dict(errors=3),
            'ping': dict(codes={'https://fatcc.com/': 502}),
            'liff endpoint or entry': dict(liff_exit=1),
            'no site has a liff': dict(liff='-'),
            'must-verify entry failed': dict(entries_exit=1),
            'no product map export': dict(export=False),
            # 生产上漏了 PEARNLY_DEPLOYMENT 的容器：CC 只用已有的生产智能体、不建不改，回读要报出来（11-07）
            'a worker without PEARNLY_DEPLOYMENT': dict(unmarked=('pearnly-production-erp-ocr-worker-1',)),
        }
        for name, kwargs in cases.items():
            with self.subTest(case=name):
                result = self.run_readback(**kwargs)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('PROBLEM', result.stdout)


class SurfacesPlan(unittest.TestCase):
    """激活前用新镜像做的预览（surfaces-plan.sh）：哪一步读不出、结果读不懂，都算没跑成。"""

    def run_plan(self, broken='', summary='{"product": "dms", "failed": {}}', noise='', rc=0, required=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'summary').write_text(f'SUMMARY {summary}\n' if summary else '')
            stub(root / 'timeout', 'shift; exec "$@"\n')
            stub(root / 'chown', 'exit 0\n')
            stub(root / 'docker', f'''echo "$*" >> "{root}/trace"
case "$*" in
  "image inspect"*) ;;
  *common_site_config.json*run*|exec*) [ "{broken}" != config ] || {{ echo "{{cut"; exit 0; }}; echo '{{"redis_cache": "redis://live:6379"}}' ;;
  *NetworkSettings*) [ "{broken}" != network ] || exit 1; echo production_runtime; echo second ;;
  *HostConfig.Dns*) [ "{broken}" != dns ] || exit 1; echo "--dns 1.1.1.1 " ;;
  *Config.Env*) [ "{broken}" != environment ] || exit 1; echo A=1; echo ;;
  run*) cp "$(printf '%s' "$*" | sed 's/.* -v \\([^ ]*common.json\\):.*/\\1/')" "{root}/conf"
        printf '%s\\n' {json.dumps(noise)}; cat "{root}/summary"; exit {rc} ;;
esac
''')
            result = subprocess.run(['bash', str(HERE / 'surfaces-plan.sh'), IMAGE], text=True, capture_output=True, timeout=30,
                                    env=dict(os.environ, PATH=f'{root}{os.pathsep}{os.environ["PATH"]}', PEARNLY_PLAN_PRODUCTS='dms',
                                             PEARNLY_PLAN_REQUIRED='1' if required else ''))
            result.runs = [l for l in (root / 'trace').read_text().splitlines() if l.startswith('run ')]
            result.conf = (root / 'conf').read_text() if (root / 'conf').exists() else ''
            return result

    def test_a_clean_preview_is_cut_off_from_the_live_cache(self):
        result = self.run_plan()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.conf), {'redis_cache': 'redis://127.0.0.1:9'})
        self.assertIn('--network production_runtime --dns 1.1.1.1 ', result.runs[0])
        old = self.run_plan(summary='', noise='No module named pearnly_core.line_surfaces', rc=1)   # 更早的镜像：没有可比的
        self.assertEqual(old.returncode, 0, old.stdout + old.stderr)
        self.assertIn('PLAN-SKIP dms', old.stdout)
        lost = self.run_plan(summary='', noise='No module named pearnly_core.line_surfaces', rc=1, required=True)   # 正式部署：丢了模块
        self.assertEqual(lost.returncode, 1)
        self.assertIn('PLAN-FAILED dms: this image has no pearnly_core.line_surfaces', lost.stdout)

    def test_a_long_summary_is_read_whole(self):
        # Linux 单个命令行参数最多 128 KB（Mac 没有这个上限，这条在 Linux 上才拦得住退回去的写法）
        for failed, code in (({}, 0), ({'x': 'y'}, 1)):
            result = self.run_plan(summary=json.dumps({'changes': 'a' * 200_000, 'failed': failed}))
            self.assertEqual(result.returncode, code, result.stderr[:500])

    def test_what_cannot_be_read_fails_the_preview(self):
        for broken in ('config', 'network', 'dns', 'environment'):
            with self.subTest(broken=broken):
                result = self.run_plan(broken)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('PLAN-FAILED dms: cannot', result.stdout)
                self.assertEqual(result.runs, [], 'no preview container with half a configuration')

    def test_a_summary_that_cannot_be_understood_fails_the_preview(self):
        for summary, rc in (('{"product": "dms", "fai', 0), ('{"product": "dms"}', 0), ('{"failed": {"a": "x"}}', 1), ('', 0), ('{"failed": {}}', 2)):
            with self.subTest(summary=summary, rc=rc):
                result = self.run_plan(summary=summary, rc=rc)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('PLAN-FAILED dms: preview exited', result.stdout)


class Driver(unittest.TestCase):
    """deploy.sh with fake git / gh / ssh: the order of calls and where it stops."""

    def run_driver(self, *args, build='success', stage='success', remote_status='ok', candidate='success',
                   busy_server=False, attach_failures=0, flows=FLOWS_OK, base_flows='', changed='', on_main=True,
                   with_map=False, tooling=None, config_rc=0, liff_rc=0, dump=True, manual='', external=False, external_rc=0,
                   external_facts=True, live=(f'{IMAGE} {OLD}',) * 3, plan_rc=0, archive_broken='', archive_lacks='', flows_unread='', started='STARTED 4242', manifest_lost=False, docker_rc=0,
                   removed='', tree_unread=False, shallow=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo, bin_dir = root / 'repo', root / 'bin'
            (repo / 'scripts/production').mkdir(parents=True)
            bin_dir.mkdir()
            for f in (DRIVER, RUNNER, READBACK, HERE / 'target.py', HERE / 'flows_inherit.py', HERE / 'surfaces-plan.sh'):
                (repo / 'scripts/production' / f.name).write_text(f.read_text())
            if with_map:  # 这个提交带产品地图：部署前配置对比要跑（git archive 交出地图与对比脚本）
                shutil.copytree(HERE.parent / 'impact', repo / 'scripts/impact')
                shutil.copy(HERE.parent / 'check-product-map.py', repo / 'scripts/check-product-map.py')
                shutil.copy(HERE / 'check-tenant-config.py', repo / 'scripts/production/check-tenant-config.py')
                # LIFF 检查本身另有离线测试；这里换成假的（不连外网），只看交给它哪些站点、认不认它的结果
                (repo / 'scripts/production/check-liff-endpoints.py').write_text(
                    f'import sys\nopen("{root}/liff-rows", "w").write(sys.stdin.read())\n'
                    f'print("  PROBLEM mrerp.pearnly.com: LIFF endpoint is /stocktake" if {liff_rc} else "  liff ok")\nsys.exit({liff_rc})\n')
            if external:  # 这个提交带站外设置对比：生产机段经同一次 SSH 传上去，本机比较换成假的（真比较另有离线测试）
                (repo / 'ext/scripts/production').mkdir(parents=True)
                shutil.copy(HERE / 'external-config-collect.py', repo / 'ext/scripts/production/external-config-collect.py')
                for name in re.search(r'^EXTERNAL_FILES="(.*?)"', DRIVER.read_text(), re.S | re.M).group(1).replace('\\\n', ' ').split():
                    (repo / 'ext' / name).parent.mkdir(parents=True, exist_ok=True)
                    (repo / 'ext' / name).touch()
                (repo / 'ext/scripts/production/check-external-config.py').write_text(
                    f'import shutil, sys\nshutil.copy(sys.argv[sys.argv.index("--facts") + 1], "{root}/external-facts")\n'
                    f'print("  BLOCK [ext:fatcc.com] erp mrerp.pearnly.com: no registration" if {external_rc} else "  站外设置对比通过")\n'
                    f'sys.exit({external_rc})\n')
            (repo / 'scripts/flows').mkdir(parents=True)
            (repo / 'scripts/flows/coverage.py').write_text(
                'import sys\nif "--deploy-note" in sys.argv: print("本批改到的存量模块（还没有流程兜底）1 个：")\n')
            trace = root / 'trace'
            # 发布标记：已有的只有 TAG（与本次脚本自己打、推上去的）；--is-ancestor 按 on_main 回
            # ls-tree 照真 git：提交里有的路径印出来，没有的什么都不印；archive 缺任何一个就整份失败
            has = (['check-tenant-config'] if with_map else []) + (['external-config-collect'] if external else []) + ([archive_broken] if archive_broken else [])
            has += ['deploy-run.sh', 'surfaces-plan.sh'] + (['check-deploy-image.py'] if tooling is not None or manifest_lost else [])
            has = [name for name in has if name != removed]
            listed = '|'.join(f'*{name}*' for name in dict.fromkeys(has)) or 'nothing'
            broken = {'': '', 'cut': f'*" archive "*{archive_broken}*) head -c 700 /dev/zero; exit 141 ;;',
                      'empty': f'*" archive "*{archive_broken}*) : ;;'}[archive_lacks or ('cut' if archive_broken else '')]
            stub(bin_dir / 'git', f'''echo "git $*" >> "{trace}"
case "$*" in
  *" ls-tree "*) {'exit 128' if tree_unread else ':'}; case "$*" in {listed}) echo found ;; esac ;;
  {broken}
  *" log --full-history -1 "*) case "$*" in *{removed or 'nothing'}*) echo c0ffee1 ;; esac ;;
  *"--is-ancestor"*) {'exit 0' if on_main else 'exit 1'} ;;
  *"tag -l"*) echo {TAG} ;;
  *"tag -a"*) printf '%s' "$*" | sed 's/.* tag -a \\([^ ]*\\).*/\\1/' > "{root}/made-tag" ;;
  *"--verify refs/tags/"*)
    want=$(printf '%s' "$*" | sed 's|.*refs/tags/||; s|\\^{{commit}}||')
    if [ "$want" = {TAG} ] || [ "$want" = "$(cat "{root}/made-tag" 2>/dev/null)" ]; then echo {SHA}; else exit 1; fi ;;
  *--is-shallow-repository*) echo {str(shallow).lower()} ;;
  *rev-parse*) echo {SHA} ;;
  *rev-list*) {f'echo {BASE}' if base_flows else ':'} ;;
  *"diff --name-only"*) printf '%s\n' {changed!r} ;;
  *show*deploy-run.sh) cat "{repo}/scripts/production/deploy-run.sh" ;;
  *show*check-deploy-image.py) {f'cat "{HERE}/check-deploy-image.py"' if tooling is not None or manifest_lost else 'exit 128'} ;;
  *show*surfaces-plan.sh) cat "{repo}/scripts/production/surfaces-plan.sh" ;;
  *" archive "*keycloak/themes*) {f'tar -c -C "{HERE.parents[1]}" infrastructure/production infrastructure/keycloak/themes scripts/production scripts/impact scripts/check-product-map.py' if tooling is not None else 'exit 128'} ;;
  *" archive "*external-config-collect*) {f'tar -c -C "{repo}/ext" .' if external else 'exit 128'} ;;
  *" archive "*) {f'tar -c -C "{repo}" scripts/impact scripts/check-product-map.py scripts/production/check-tenant-config.py scripts/production/check-liff-endpoints.py' if with_map else 'exit 128'} ;;
esac
''')
            stub(bin_dir / 'docker', f'exit {docker_rc}\n')   # 部署工具预检要看正在跑的容器挂了什么：测试里没有
            stub(bin_dir / 'gh', f'''echo "gh $*" >> "{trace}"
case "$1 $2" in
  "api repos/{{owner}}/{{repo}}/commits/{SHA}/status") {'exit 1' if flows_unread == 'this' else f'echo "{flows}"' if flows else ':'} ;;
  "api repos/{{owner}}/{{repo}}/commits/{BASE}/status") {'exit 1' if flows_unread == 'base' else f"echo '{base_flows}'" if base_flows else ':'} ;;
  "workflow run") ;;
  "run list")
    case "$*" in
      *"length"*) echo 0 ;;
      *build-production*) echo "101 {SHA}" ;;
      *stage-production*) echo "202 {SHA}" ;;
    esac ;;
  "run view")
    case "$*" in
      *"Verify the candidate"*) echo {candidate} ;;
      *"101 "*) echo "completed|{build}|" ;;
      *"202 "*) echo "completed|{stage}|" ;;
    esac ;;
  "run download") mkdir -p "${{@: -1}}"; echo "ghcr.io/skin306152-star/pearnly/frappe@{DIGEST}" > "${{@: -1}}/image-digest.txt" ;;
esac
''')
            stub(bin_dir / 'fake-ssh', f'''printf 'ssh %s\\n' "$(printf '%s' "$*" | tr '\\n' ' ')" >> "{trace}"
case "$*" in
  *"--map-b64"*) cat > "{root}/config-script"; echo "  tenants read: erp 2"; {('case "$*" in *external-config-collect*) echo \'__EXT {"version": 1, "sites": {}}\' ;; esac;' if external_facts else '')} {('echo "__MANUAL ' + manual + '";') if manual else ''} {''.join(f'echo "__LIVE {row}"; ' for row in live)}{('echo ' + repr(json.dumps({"erp": [{"site": "mrerp.pearnly.com", "keys": {"pearnly_line_liff_id": "1-a"}}, {"site": "gize.pearnly.com", "keys": {"pearnly_line_liff_id": None}}], "dms": {"error": "x"}})) + ' >&2;') if dump else ''} {'echo "  BLOCK erp mrerp.pearnly.com pearnly_x"; exit 1' if config_rc else 'echo "  tenant config check passed"'} ;;
  *"bash -s"*) cat > "{root}/plan-script"; {f'sed "/^#!/,\\$d; s|/opt/pearnly/deploy|{tooling}|" "{root}/plan-script" | bash;' if tooling else ''} echo 'SUMMARY {{"product": "cowork", "ok": ["ccx.pearnly.com rich_menu"], "drift": ["erpcowork.pearnly.com rich_menu"], "skipped": {{"ccdemo.pearnly.com rich_menu": "no LINE channel credentials"}}, "failed": {{}}, "changes": {{"erpcowork.pearnly.com rich_menu": {{"zh:intake": {{"image": "same", "text": ["cell 1 label: a -> b"]}}}}}}}}'; {'echo "PLAN-FAILED dms: preview exited 2"; exit 1' if plan_rc else ':'} ;;
  *"nohup bash"*) cat > /dev/null; {'echo "BUSY abc"' if busy_server else f'echo "{started}"'} ;;
  *"tail -n"*)
    n=$(cat "{root}/attach-count" 2>/dev/null || echo 0); echo $((n + 1)) > "{root}/attach-count"
    if [ "$n" -lt {attach_failures} ]; then echo "== start"; exit 255; fi
    echo "== DEPLOY DONE"; echo "__STATUS {remote_status}" ;;
esac
''')
            env = dict(os.environ, PATH=f'{bin_dir}{os.pathsep}{os.environ["PATH"]}',
                       PEARNLY_DEPLOY_SSH=str(bin_dir / 'fake-ssh'), PEARNLY_DEPLOY_POLL_SECONDS='0',
                       PEARNLY_DEPLOY_RECONNECT_SECONDS='0')
            result = subprocess.run(['bash', str(repo / 'scripts/production/deploy.sh'), *args], env=env, text=True,
                                    capture_output=True, timeout=60)
            calls = trace.read_text().splitlines() if trace.exists() else []
            return result, calls

    @staticmethod
    def kinds(calls):
        out = []
        for c in calls:
            if c.startswith('gh workflow run'):
                out.append('dispatch ' + c.split()[3])
            elif c.startswith('ssh') and 'nohup bash' in c:
                out.append('ssh start')
            elif c.startswith('ssh') and '--map-b64' in c:
                out.append('ssh config')
            elif c.startswith('ssh'):
                out.append('ssh attach')
        return out

    def test_full_run_chains_every_step_once(self):
        result, calls = self.run_driver()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.kinds(calls), ['dispatch build-production.yml', 'dispatch stage-production.yml',
                                             'ssh start', 'ssh attach'])
        stage = next(c for c in calls if 'stage-production.yml' in c and 'workflow run' in c)
        self.assertIn(f'digest={DIGEST}', stage)
        self.assertIn('部署完成', result.stdout)

    def test_flow_cases_gate_the_deploy(self):
        cases = {
            'no result': (dict(flows=''), '找不到全套流程结果'),
            'failed': (dict(flows='failure all flows; 1 flows; datasets new,old; 3/4 runs passed; 800s'), '流程用例没通过'),
            'only affected flows': (dict(flows='success base 0123456789ab; 1 flows; datasets new,old; 4/4 runs passed; 800s'),
                                    '只跑过受影响的流程'),
            'product change since the last full suite': (
                dict(flows='', base_flows='["success", "all flows; 70 flows; 70/70 runs passed"]',
                     changed='apps/pearnly_dms/pearnly_dms/x.py'), '改到了产品路径'),
        }
        for name, (kwargs, message) in cases.items():
            with self.subTest(case=name):
                result, calls = self.run_driver(**kwargs)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertEqual(self.kinds(calls), [])
                self.assertIn(message, result.stderr)
                self.assertIn('生产没动', result.stderr)
                self.assertIn('scripts/flows/run.py --all --post-status', result.stderr)
        result, calls = self.run_driver(with_map=True)
        self.assertIn('流程用例：all flows', result.stdout)
        self.assertIn('本批改到的存量模块', result.stdout)  # 存量提醒显示、不挡部署
        self.assertEqual(result.returncode, 0, result.stderr)
        result, calls = self.run_driver('--dry-run', flows='')
        self.assertEqual(result.returncode, 1)
        self.assertIn('找不到全套流程结果', result.stderr)
        # 沿用：本提交没有全套，首父链上的全套之后只改了测试 → 照常部署，打印沿用哪个提交和文件
        result, calls = self.run_driver(flows='', base_flows='["success", "all flows; 70 flows; 70/70 runs passed"]',
                                        changed='scripts/sample-verify-dms-cards.py')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'沿用 {BASE[:8]} 的全套，之后只改了：scripts/sample-verify-dms-cards.py', result.stdout)
        self.assertEqual(self.kinds(calls)[0], 'dispatch build-production.yml')

    def test_failed_build_stops_before_production(self):
        result, calls = self.run_driver(build='failure')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.kinds(calls), ['dispatch build-production.yml'])
        self.assertIn('生产没动', result.stderr)

    def test_failed_candidate_checks_stop_before_stage(self):
        result, calls = self.run_driver(candidate='failure')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.kinds(calls), ['dispatch build-production.yml'])

    def test_failed_stage_stops_before_ssh(self):
        result, calls = self.run_driver(stage='failure')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.kinds(calls), ['dispatch build-production.yml', 'dispatch stage-production.yml'])
        self.assertIn(f'--digest {DIGEST}', result.stderr)

    def test_deploy_tags_main_and_builds_the_tag(self):
        result, calls = self.run_driver()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        made = [c for c in calls if c.startswith('git') and ' tag -a ' in c]
        self.assertEqual(len(made), 1)
        tag = made[0].split(' tag -a ')[1].split()[0]
        self.assertRegex(tag, r'^release-\d{8}-\d{4}$')
        self.assertIn(f'{SHA} -m', made[0])  # 标记打在远端 main 当前提交
        self.assertTrue(any(c.startswith('git') and f'push -q origin refs/tags/{tag}' in c for c in calls))
        build = next(c for c in calls if 'workflow run build-production.yml' in c)
        stage = next(c for c in calls if 'workflow run stage-production.yml' in c)
        self.assertIn(f'--ref {tag}', build)
        self.assertIn(f'--ref {tag}', stage)
        self.assertTrue(any('run list' in c and f'--branch {tag}' in c for c in calls))
        self.assertFalse(any('run list' in c and '--branch main' in c for c in calls))
        self.assertIn(f'发布标记 {tag}', result.stdout)

    def test_existing_tag_is_deployed_without_a_new_one(self):
        result, calls = self.run_driver('--tag', TAG)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any(' tag -a ' in c or 'refs/tags/' in c and ' push ' in c for c in calls))
        self.assertIn(f'--ref {TAG}', next(c for c in calls if 'workflow run build-production.yml' in c))

    def test_tag_off_main_or_unknown_stops_before_anything(self):
        result, calls = self.run_driver('--tag', TAG, on_main=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('不在 main 上', result.stderr)
        self.assertEqual(self.kinds(calls), [])
        result, calls = self.run_driver('--tag', 'release-20200101-0000')
        self.assertEqual(result.returncode, 1)
        self.assertIn('没有发布标记', result.stderr)
        self.assertEqual(self.kinds(calls), [])

    def test_bad_arguments_are_refused(self):
        for args in (('--tag', 'v1.0'), ('--digest', DIGEST)):
            with self.subTest(args=args):
                result, calls = self.run_driver(*args)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(calls, [])

    def test_tenant_config_is_compared_once_before_the_build_and_in_the_dry_run(self):
        result, calls = self.run_driver(with_map=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh config', 'dispatch build-production.yml', 'dispatch stage-production.yml',
                                             'ssh start', 'ssh attach'])
        self.assertIn('租户配置对比通过', result.stdout)
        result, calls = self.run_driver('--dry-run', with_map=True)
        self.assertEqual(self.kinds(calls)[0], 'ssh config')
        self.assertIn('│   tenant config check passed', result.stdout)
        for args in ((), ('--dry-run',)):
            with self.subTest(args=args):
                result, calls = self.run_driver(*args, with_map=True, config_rc=1)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.kinds(calls), ['ssh config'])
                self.assertIn('BLOCK erp mrerp.pearnly.com', result.stdout)
                self.assertIn('正式租户的配置与测试租户对不上', result.stderr)
                self.assertIn('没有绕过开关', result.stderr)
        # 提交里还没有产品地图（更早的标记）：跳过，不连生产
        result, calls = self.run_driver('--dry-run')
        self.assertIn('还没有产品地图，跳过', result.stdout)
        self.assertEqual(self.kinds(calls), [])

    def test_liff_endpoints_are_checked_before_the_build_from_the_dumped_site_config(self):
        result, calls = self.run_driver(with_map=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('LIFF 落地地址通过', result.stdout)
        self.assertEqual(self.kinds(calls)[:2], ['ssh config', 'dispatch build-production.yml'])
        result, calls = self.run_driver(with_map=True, liff_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.kinds(calls), ['ssh config'])
        self.assertIn('PROBLEM mrerp.pearnly.com: LIFF endpoint is /stocktake', result.stdout)
        self.assertIn('LIFF 落地地址或从 LINE 进网页的入口不对', result.stderr)
        self.assertIn('没有绕过开关', result.stderr)
        result, calls = self.run_driver('--dry-run', with_map=True, dump=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('读不到生产机回传的站点配置', result.stderr)

    def test_checks_that_cannot_be_taken_from_the_commit_stop_the_deployment(self):
        # D-247：取到一半断了、git 说成功却是空的，和「更早的标记没有这项检查」是两回事，不能跳过接着部署
        for args, part, how in ((), 'check-tenant-config', 'cut'), (('--dry-run',), 'check-tenant-config', 'empty'), \
                ((), 'external-config-collect', 'empty'), (('--dry-run',), 'external-config-collect', 'cut'), \
                ((), 'count-lost-retries', 'cut'), (('--dry-run',), 'check-host-state', 'empty'):
            with self.subTest(args=args, part=part, how=how):
                result, calls = self.run_driver(*args, with_map=True, external=True, archive_broken=part, archive_lacks=how)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertRegex(result.stderr, '没能从提交|取出的核对脚本不全')
                self.assertNotIn('跳过', result.stdout)
                self.assertEqual(self.kinds(calls), [])

    def test_a_check_removed_or_renamed_since_is_not_taken_for_an_older_commit(self):
        # D-250：主脚本被删或改名时提交里也没有它，以前当成「更早的标记没有这项检查」跳过
        for args, removed in (((), 'check-tenant-config'), (('--dry-run',), 'external-config-collect'), (('--dry-run',), 'surfaces-plan.sh'),
                              (('--dry-run',), 'check-deploy-image.py'), (('--dry-run',), 'deploy-run.sh')):
            with self.subTest(args=args, removed=removed):
                result, calls = self.run_driver(*args, with_map=True, external=True, removed=removed)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('但它以前有（最后一次动它的是 c0ffee1）', result.stderr)
                self.assertFalse([c for c in self.kinds(calls) if c.startswith('dispatch') or c == 'ssh start'])
        result, calls = self.run_driver(shallow=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('历史不全', result.stderr)
        self.assertEqual(self.kinds(calls), [])
        result, calls = self.run_driver(with_map=True, tree_unread=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('读不出提交', result.stderr)
        self.assertEqual(self.kinds(calls), [])

    def test_a_file_lost_in_a_merge_is_found_in_the_real_history(self):
        # 真 git：从旧处分出的分支合并时丢了文件，不带 --full-history 查不到它以前有过
        with tempfile.TemporaryDirectory() as folder:
            git = lambda *a: subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.test', '-c', 'core.hooksPath=/dev/null', '-C', folder, *a],
                                            text=True, capture_output=True, check=True).stdout.strip()
            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', 'start')
            start = git('rev-parse', 'HEAD')
            (Path(folder) / 'check.py').write_text('x')
            git('add', '.'); git('commit', '-q', '-m', 'add')
            added = git('rev-parse', 'HEAD')
            git('checkout', '-q', '-b', 'side', start)
            git('commit', '-q', '--allow-empty', '-m', 'side')
            git('merge', '-q', '--no-commit', '--no-ff', 'main'); git('rm', '-qf', 'check.py'); git('commit', '-q', '-m', 'merge')
            body = re.search(r'^not_yet\(\) \{.*?^\}', DRIVER.read_text(), re.S | re.M).group(0)
            ask = lambda sha: subprocess.run(['bash', '-c', 'set -euo pipefail; stop() { echo "$1"; exit 9; }\n' + body
                                              + '\nREPO=$1 sha=$2 short=$2; if not_yet check.py; then echo older; else echo has; fi', '-', folder, sha],
                                             text=True, capture_output=True)
            self.assertEqual((ask(start).stdout, ask(added).stdout), ('older\n', 'has\n'))
            lost = ask(git('rev-parse', 'HEAD'))
            self.assertEqual(lost.returncode, 9, lost.stdout + lost.stderr)
            self.assertIn('但它以前有', lost.stdout)

    def test_a_flow_result_that_cannot_be_read_is_not_taken_for_none(self):
        # 读不到本提交（或中间那个提交）的结果时沿用更早的全套，会把「没通过」放过去
        for unread in ('this', 'base'):
            with self.subTest(unread=unread):
                result, calls = self.run_driver(flows='', base_flows='["success","all flows; 1 flows"]', changed='docs/a.md', flows_unread=unread)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('读不到', result.stderr)
                self.assertEqual(self.kinds(calls), [])

    def test_external_settings_ride_the_same_ssh_and_block_before_the_build(self):
        result, calls = self.run_driver(with_map=True, external=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.kinds(calls)[:2], ['ssh config', 'dispatch build-production.yml'])   # 不多一次 SSH
        config = next(c for c in calls if c.startswith('ssh') and '--map-b64' in c)
        self.assertIn('external-config-collect', config)
        self.assertIn('站外设置对比通过', result.stdout)
        self.assertNotIn('__EXT', result.stdout)
        for args in ((), ('--dry-run',)):
            with self.subTest(args=args):
                result, calls = self.run_driver(*args, with_map=True, external=True, external_rc=1)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(self.kinds(calls), ['ssh config'])
                self.assertIn('BLOCK [ext:fatcc.com] erp mrerp.pearnly.com', result.stdout)
                self.assertIn('站外设置不对', result.stderr)
                self.assertIn('没有绕过开关', result.stderr)
        result, calls = self.run_driver('--dry-run', with_map=True, external=True, external_facts=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('读不到生产机回传的站外设置', result.stderr)
        # 更早的标记没有这几个脚本：租户配置对比照跑，站外设置对比跳过
        result, calls = self.run_driver(with_map=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('站外设置对比：提交', result.stdout)
        self.assertNotIn('external-config-collect', next(c for c in calls if '--map-b64' in c))

    def test_containers_restarted_after_the_last_readback_are_listed_not_blocking(self):
        result, calls = self.run_driver(with_map=True, manual='pearnly-production-erp-web-1 2026-11-04T10:00:00Z')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('上次回读通过之后被重启 / 重建过的生产容器', result.stdout)
        self.assertIn('pearnly-production-erp-web-1 2026-11-04T10:00:00Z', result.stdout)
        self.assertNotIn('__MANUAL', result.stdout)
        result, calls = self.run_driver(with_map=True, manual='unknown')
        self.assertIn('还没有回读通过的时间记录', result.stdout)
        config = next(c for c in calls if '--map-b64' in c)
        self.assertIn('last-readback-ok', config)

    def test_failed_config_on_the_server_leaves_services_alone(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', remote_status='failed config')
        self.assertEqual(result.returncode, 1)
        self.assertIn('激活前的租户配置对比没过', result.stderr)
        self.assertIn('生产服务没动', result.stderr)

    def test_dry_run_previews_line_surfaces_with_the_given_image(self):
        other = 'sha256:' + 'd' * 64
        # 演练之后还要核生产 SSH 密钥与目标（测试里没有，停在那一步）；这里只看预览那一段
        result, calls = self.run_driver('--dry-run', '--digest', other, with_map=True)
        self.assertIn('站外 LINE 表面预览完', result.stdout, result.stdout + result.stderr)
        plan = [c for c in calls if c.startswith('ssh') and 'bash -s' in c]
        self.assertEqual(len(plan), 1)
        self.assertIn(f"pearnly/frappe@{other}", plan[0])
        self.assertIn('将发布 erpcowork.pearnly.com rich_menu：1 套（图：same）', result.stdout)
        self.assertIn('zh:intake  图 same；cell 1 label: a -> b', result.stdout)
        self.assertIn('无变化 ccx.pearnly.com rich_menu', result.stdout)
        self.assertIn('跳过 ccdemo.pearnly.com rich_menu：no LINE channel credentials', result.stdout)
        self.assertFalse([c for c in calls if 'nohup bash' in c])
        result, calls = self.run_driver('--dry-run', with_map=True)
        self.assertIn(f"pearnly/frappe@{DIGEST}", [c for c in calls if 'bash -s' in c][0])
        result, calls = self.run_driver('--dry-run', with_map=True, plan_rc=1)
        self.assertEqual(result.returncode, 1)
        self.assertIn('站外 LINE 表面预览没跑成', result.stderr)

    def test_dry_run_checks_the_deploy_tooling_like_the_deployment_does(self):
        # 12-26：演练全过，正式部署停在「同步工具」——样式改名，生产机上留着上一版的
        with tempfile.TemporaryDirectory() as folder:
            server = Path(folder) / 'deploy'
            for relative in ('infrastructure/production', 'infrastructure/keycloak/themes', 'scripts/production'):
                shutil.copytree(HERE.parents[1] / relative, server / relative)
            old = server / 'infrastructure/keycloak/themes/pearnly-ai/login/resources/css/ai.0000000000.css'
            old.write_text('a{}')
            result, calls = self.run_driver('--dry-run', with_map=True, tooling=server)
            self.assertIn('will move aside when the login service restarts: ' + str(old.relative_to(server)), result.stdout, result.stderr)
            self.assertIn('部署工具核对通过', result.stdout)
            self.assertIn('站外 LINE 表面预览完', result.stdout)
            self.assertTrue(old.exists(), 'the rehearsal only reads')
            self.assertEqual(len([c for c in calls if c.startswith('ssh')]), 2, 'no extra connection to production')
            clash = server / 'scripts/production/deploy.sh'
            clash.unlink()
            clash.mkdir()
            result, _calls = self.run_driver('--dry-run', with_map=True, tooling=server)
            self.assertEqual(result.returncode, 1)
            self.assertIn('照现在这样部署会停在「同步工具」', result.stderr)
            # 预检自己崩溃（退出码也是 1）不说成「上面 BLOCK 行」
            clash.rmdir()
            shutil.copy(HERE / 'deploy.sh', clash)
            (server / 'scripts/production/old-name.sh').write_text('echo old\n')
            result, _calls = self.run_driver('--dry-run', with_map=True, tooling=server, docker_rc=1)
            self.assertEqual(result.returncode, 1)
            self.assertIn('部署工具核对没跑成（退出码 1，没有 BLOCK 行）', result.stderr)
            self.assertNotIn('照现在这样部署会停在', result.stderr)
        result, _calls = self.run_driver('--dry-run', with_map=True, manifest_lost=True)  # 有这项预检、本机清单没生成：不当成跳过
        self.assertEqual(result.returncode, 1)
        self.assertIn('部署工具核对没跑成（没有结果）', result.stderr)
        result, _calls = self.run_driver('--dry-run', with_map=True)  # 更早的标记没有这项
        self.assertIn('还没有这项预检，跳过', result.stdout)

    def test_the_running_image_comes_from_production_not_from_old_github_runs(self):
        # GitHub 的放镜像 / 构建运行记录会被清掉（10-31 至 12-19 整段没了）：演练一次都不查它们
        result, calls = self.run_driver('--dry-run', with_map=True)
        self.assertIn(f'生产正在跑：提交 {OLD[:8]}，{DIGEST}', result.stdout)
        self.assertNotIn('__LIVE', result.stdout)
        self.assertFalse([c for c in calls if c.startswith(('gh run list', 'gh run view'))])
        self.assertIn('pearnly-production-dms-web-1', next(c for c in calls if '--map-b64' in c))
        for live in ((), (f'{IMAGE} {OLD}', f'{IMAGE} {SHA}')):   # 读不到、或三个产品不是同一份：不猜，说清怎么接着做
            with self.subTest(live=live):
                result, calls = self.run_driver('--dry-run', with_map=True, live=live)
                self.assertEqual(result.returncode, 1)
                self.assertIn('没读到生产正在跑的镜像', result.stderr)
                self.assertIn('--digest', result.stderr)
                self.assertFalse([c for c in calls if 'bash -s' in c])
                result, calls = self.run_driver(with_map=True, live=live)   # 正式部署用自己构建的镜像，不受影响
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn('本批改到的存量模块', result.stdout)

    def test_the_batch_list_after_a_deploy_starts_from_what_ran_before_it(self):
        # 部署完再查「最近一次放镜像」得到的就是这次自己，清单从没打出来过；起点改为部署前生产在跑的提交
        result, calls = self.run_driver(with_map=True, changed='apps/x.py')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'本批（{OLD[:8]}..{SHA[:8]}）真机单与上线必验', result.stdout)

    def test_dry_run_makes_no_tag(self):
        result, calls = self.run_driver('--dry-run')
        self.assertFalse(any(' tag -a ' in c for c in calls))
        self.assertFalse(any(' push ' in c for c in calls if c.startswith('git')))

    def test_digest_and_skip_stage_go_straight_to_the_server(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh start', 'ssh attach'])

    def test_busy_server_is_left_alone(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', busy_server=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.kinds(calls), ['ssh start'])
        self.assertIn('已有一次部署在跑', result.stderr)

    def test_product_failure_is_reported_without_rollback(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', remote_status='failed cowork')
        self.assertEqual(result.returncode, 1)
        self.assertIn('激活 cowork 失败', result.stderr)
        self.assertIn('不自动回滚', result.stderr)
        self.assertFalse([c for c in calls if 'activate' in c and 'ssh' in c and 'rollback' in c])

    def test_lost_connection_reattaches_without_repeating_lines(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', attach_failures=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh start', 'ssh attach', 'ssh attach', 'ssh attach'])
        attaches = [c for c in calls if c.startswith('ssh') and 'tail -n' in c]
        self.assertIn('tail -n +1 ', attaches[0])
        self.assertIn('tail -n +2 ', attaches[1])
        self.assertIn('tail -n +3 ', attaches[2])

    def test_interrupted_server_run_stops_with_guidance(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', remote_status='running dms')
        self.assertEqual(result.returncode, 1)
        self.assertIn('部署进程已经不在', result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh start', 'ssh attach'])

    def test_resume_starts_from_the_failed_step_on_the_server_only(self):
        result, calls = self.run_driver('--resume', '--tag', TAG, '--digest', DIGEST, started='STARTED 4242 surfaces')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh start', 'ssh attach'], 'no flows gate, config SSH, build or stage')
        self.assertFalse([c for c in calls if c.startswith('gh ')])
        start = next(c for c in calls if 'nohup bash' in c)
        self.assertIn("'failed surfaces'|'failed foundation'|'failed readback'", start)
        self.assertIn('--from', start)
        self.assertNotIn('rm -f', start, 'the failed status is what the server resumes from')
        self.assertIn('从「surfaces」接着做', result.stdout)

    def test_resume_refuses_a_deploy_that_stopped_before_activation_finished(self):
        result, calls = self.run_driver('--resume', '--tag', TAG, '--digest', DIGEST, started='NORESUME failed cowork')
        self.assertEqual(result.returncode, 1)
        self.assertIn('不能续跑', result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh start'])
        result, calls = self.run_driver('--resume', '--tag', TAG)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.kinds(calls), [])

    def test_failed_surfaces_points_at_resume(self):
        result, calls = self.run_driver('--tag', TAG, '--digest', DIGEST, '--skip-stage', remote_status='failed surfaces')
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'deploy.sh --resume --tag {TAG} --digest {DIGEST}', result.stderr)

    def test_attach_only_reads(self):
        result, calls = self.run_driver('--attach')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.kinds(calls), ['ssh attach'])


if __name__ == '__main__':
    unittest.main()
