"""Offline shell orchestration tests: no Docker, host changes, or tenant data."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).with_name('activate-product.sh')
CHECKER = Path(__file__).with_name('check-deploy-image.py')
IMAGE = 'ghcr.io/skin306152-star/pearnly/frappe@sha256:' + 'a' * 64
LEGACY_IMAGE = 'ghcr.io/skin306152-star/pearnly/frappe@sha256:' + 'b' * 64
DMS_IMAGE = 'ghcr.io/skin306152-star/pearnly/frappe@sha256:' + 'c' * 64
COWORK_IMAGE = 'ghcr.io/skin306152-star/pearnly/frappe@sha256:' + 'd' * 64


def activated_services(product):
    """Containers `activate-product.sh` recreates for one product, in order.

    DMS runs an extra queue worker for the manual snapshot synchronization; the
    other products must not get it. Cowork runs its long queue (reconciliation jobs
    that wait on recognition) in a separate worker pool.
    """
    suffixes = ['web', 'worker', 'ocr-worker', 'ocr-dispatch', 'scheduler', 'socketio', 'frontend']
    if product == 'dms':
        suffixes.insert(3, 'sync-worker')
    if product == 'erp':
        suffixes.insert(3, 'masters-worker')  # Express / MR.ERP 主档同步的 erp_masters 道
    if product == 'cowork':
        suffixes.insert(3, 'long-worker')
    return [f'{product}-{suffix}' for suffix in suffixes]


class DeployToolingMatch(unittest.TestCase):
    """The activation gate that compares the server's deploy copy with the image's copy."""

    CSS = 'infrastructure/keycloak/themes/pearnly-ai/login/resources/css/'

    def run_checker(self, mutate=lambda image_copy, deploy_root: None, *extra, manifest=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image_copy, deploy_root = root / 'image', root / 'deploy'
            for relative in ('infrastructure/production', 'scripts/production', self.CSS):
                (image_copy / relative).mkdir(parents=True)
                (deploy_root / relative).mkdir(parents=True)
                for name, body, mode in (('compose.yml', 'services: {}\n', 0o644),
                                         ('provision-agent.py', '#!/usr/bin/env python3\n', 0o755)):
                    for base in (image_copy, deploy_root):
                        target = base / relative / name
                        target.write_text(body)
                        target.chmod(mode)
            fake = root / 'docker'
            fake.write_text('#!/bin/sh\ncase "$1" in\n'
                            '  cp) mkdir -p "$3" && cp -a "$FAKE_IMAGE_COPY/." "$3/" ;;\n'
                            '  ps) [ -e "$FAKE_MOUNTS.down" ] && exit 1; [ -s "$FAKE_MOUNTS" ] && echo c1 ;;\n'
                            '  inspect) [ -e "$FAKE_MOUNTS.gone" ] && { rm "$FAKE_MOUNTS.gone"; exit 1; }; cat "$FAKE_MOUNTS" ;;\n'
                            'esac\nexit 0\n')
            fake.chmod(0o755)
            mutate(image_copy, deploy_root)
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ['PATH'], FAKE_IMAGE_COPY=str(image_copy),
                       FAKE_MOUNTS=str(root / 'mounts'),
                       PEARNLY_HOST_ROOT=str(root / 'host'))
            files = lambda base: sorted(p.relative_to(base).as_posix() for p in base.rglob('*') if p.is_file())  # noqa: E731
            before = files(deploy_root)
            if manifest:
                described = subprocess.run(['python3', str(CHECKER), '--describe', str(image_copy)], text=True, capture_output=True, timeout=10)
                result = subprocess.run(['python3', str(CHECKER), '--manifest', str(deploy_root)], env=env, input=described.stdout,
                                        text=True, capture_output=True, timeout=10)
                self.assertEqual(files(deploy_root), before, 'the preview only reads')
                return result
            arguments = [str(root / 'state/retired') if a == 'KEEP' else a for a in extra]
            result = subprocess.run(['python3', str(CHECKER), IMAGE, str(deploy_root), *arguments], env=env,
                                    text=True, capture_output=True, timeout=10)
            self.deployed = files(deploy_root)
            self.kept = [name for name in files(root / 'state/retired') if not name.endswith('.release')] if (root / 'state/retired').exists() else []
            return result

    def test_same_tooling_passes(self):
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_missing_edited_or_extra_file_fails(self):
        def missing(image_copy, deploy_root):
            (deploy_root / 'scripts/production/provision-agent.py').unlink()

        def edited(image_copy, deploy_root):
            (deploy_root / 'infrastructure/production/compose.yml').write_text('services: {changed: 1}\n')

        def lost_executable_bit(image_copy, deploy_root):
            (deploy_root / 'scripts/production/provision-agent.py').chmod(0o644)

        def extra(image_copy, deploy_root):
            (deploy_root / 'scripts/production/hand-edited.sh').write_text('echo hi\n')

        for name, mutate in (('missing', missing), ('edited', edited),
                             ('lost executable bit', lost_executable_bit), ('extra', extra)):
            with self.subTest(case=name):
                result = self.run_checker(mutate)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn('not the copy that ships with this image', result.stderr)

    def renamed(self, image_copy, deploy_root):
        """上一版留下的：一个改了名的脚本、一个改了名的登录页样式（12-26 部署停在这里）。"""
        (deploy_root / 'scripts/production/old-name.sh').write_text('echo old\n')
        (deploy_root / self.CSS / 'ai.old.css').write_text('a{}')

    def test_files_of_an_earlier_release_are_moved_aside_before_the_check(self):
        result = self.run_checker(self.renamed, '--retire', 'KEEP')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('scripts/production/old-name.sh', self.deployed)
        self.assertEqual(self.kept, ['tools/scripts/production/old-name.sh'])
        # 登录服务还没重启，旧登录页还在用旧样式：先留着、写明，不算不同源
        self.assertIn(self.CSS + 'ai.old.css', self.deployed)
        self.assertIn('ai.old.css', result.stdout)

    def test_old_login_page_files_go_when_the_login_service_restarts(self):
        result = self.run_checker(self.renamed, '--retire-themes', 'KEEP')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(self.CSS + 'ai.old.css', self.deployed)
        self.assertEqual(self.kept, ['themes/' + self.CSS + 'ai.old.css'])

    def test_a_file_the_host_still_points_at_is_kept_and_stops_the_deploy(self):
        def referenced(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            unit = deploy_root.parent / 'host/etc/systemd/system/x.service'
            unit.parent.mkdir(parents=True)
            unit.write_text(f'ExecStart={deploy_root}/scripts/production/old-name.sh\n')

        result = self.run_checker(referenced, '--retire', 'KEEP')
        self.assertEqual(result.returncode, 1)
        self.assertIn('x.service still points at it', result.stderr)
        self.assertIn('scripts/production/old-name.sh', self.deployed)
        preview = self.run_checker(referenced, manifest=True)
        self.assertEqual(preview.returncode, 1, preview.stdout)
        self.assertIn('BLOCK scripts/production/old-name.sh', preview.stdout)

    def test_every_place_on_the_host_that_can_point_at_the_tooling_is_read(self):
        # D-144：服务的附加设置、证书续期钩子、每日任务原来都没查，指着的旧文件照样被移走
        for place in ('etc/systemd/system/x.service.d/10-env.conf', 'etc/letsencrypt/renewal-hooks/deploy/reload', 'etc/cron.daily/pearnly',
                      'etc/letsencrypt/renewal/a.example.test.conf', 'etc/nginx/conf.d/a.conf',
                      'link:etc/letsencrypt/renewal-hooks/post/reload'):
            def referenced(image_copy, deploy_root, place=place):
                self.renamed(image_copy, deploy_root)
                target = deploy_root.parent / 'host' / place.removeprefix('link:')
                target.parent.mkdir(parents=True)
                if place.startswith('link:'):
                    target.symlink_to(deploy_root / 'scripts/production/old-name.sh')
                else:
                    target.write_text(f'run {deploy_root}/scripts/production/old-name.sh\n')

            with self.subTest(place=place):
                result = self.run_checker(referenced, '--retire', 'KEEP')
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(place.rsplit('/', 1)[1] + ' still points at it', result.stderr)
                self.assertNotIn('docker cp', result.stderr, 'copying again cannot fix this one')
                self.assertIn('scripts/production/old-name.sh', self.deployed)
                self.assertEqual(self.run_checker(referenced, manifest=True).returncode, 1)

    def test_a_file_a_running_container_mounts_stays_until_the_container_is_replaced(self):
        def mounted(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            (deploy_root.parent / 'mounts').write_text(f'/erp-web-1\t/sites\t{deploy_root}/scripts/production/old-name.sh\n')

        for extra in (('--retire', 'KEEP'), ()):
            result = self.run_checker(mounted, *extra)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('scripts/production/old-name.sh', self.deployed)
            self.assertIn('once the running container erp-web-1 is replaced', result.stdout)
        preview = self.run_checker(mounted, manifest=True)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn('will stay until the running container erp-web-1 is replaced', preview.stdout)

        def one_ended(image_copy, deploy_root):   # 两条命令之间有个一次性容器结束了：再查一遍，不停下
            mounted(image_copy, deploy_root)
            (deploy_root.parent / 'mounts.gone').write_text('')

        result = self.run_checker(one_ended, '--retire', 'KEEP')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('scripts/production/old-name.sh', self.deployed)

        def unreadable(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            (deploy_root.parent / 'mounts.down').write_text('')

        result = self.run_checker(unreadable, '--retire', 'KEEP')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('scripts/production/old-name.sh', self.deployed, 'nothing moves while the containers cannot be read')

    def test_a_move_that_stopped_half_way_keeps_what_it_already_moved(self):
        def half(image_copy, deploy_root):
            """第一次移走 older.sh 后断了：同一版再跑，前一半还在。"""
            older = deploy_root / 'scripts/production/older.sh'
            older.write_text('by hand')
            first = subprocess.run(['python3', str(CHECKER), IMAGE, str(deploy_root), '--retire', str(deploy_root.parent / 'state/retired')],
                                   env=dict(os.environ, PATH=str(deploy_root.parent) + os.pathsep + os.environ['PATH'], FAKE_IMAGE_COPY=str(image_copy),
                                            FAKE_MOUNTS=str(deploy_root.parent / 'mounts'), PEARNLY_HOST_ROOT=str(deploy_root.parent / 'host')),
                                   text=True, capture_output=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.renamed(image_copy, deploy_root)

        self.run_checker(half, '--retire', 'KEEP')
        self.assertEqual(self.kept, ['tools/scripts/production/old-name.sh', 'tools/scripts/production/older.sh'])

    def test_nothing_moves_when_the_copy_is_of_another_release(self):
        def other(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            (deploy_root / 'infrastructure/production/compose.yml').write_text('services: {newer: 1}\n')

        result = self.run_checker(other, '--retire', 'KEEP')
        self.assertEqual(result.returncode, 1)
        self.assertIn('docker cp', result.stderr)
        self.assertIn('scripts/production/old-name.sh', self.deployed)

    def test_the_advice_for_leftovers_alone_is_the_command_that_removes_them(self):
        result = self.run_checker(self.renamed)
        self.assertEqual(result.returncode, 1)
        self.assertIn('--retire', result.stderr)
        self.assertNotIn('docker create', result.stderr)

    def test_the_activation_scripts_move_old_files_aside_too(self):
        for name in ('activate-product.sh', 'activate-foundation.sh'):
            line = next(l for l in SOURCE.with_name(name).read_text().splitlines() if 'check-deploy-image.py' in l and '--retire-themes' not in l)
            self.assertTrue(line.endswith('--retire /opt/pearnly/state/retired-tooling'), line)

    def test_only_the_latest_retired_files_are_kept(self):
        def again(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            earlier = deploy_root.parent / 'state/retired/tools/scripts/production/older.sh'
            earlier.parent.mkdir(parents=True)
            earlier.write_text('x')

        self.run_checker(again, '--retire', 'KEEP')
        self.assertEqual(self.kept, ['tools/scripts/production/old-name.sh'])

    def test_an_image_without_a_directory_never_empties_the_server(self):
        def lost(image_copy, deploy_root):
            for path in (image_copy / 'scripts/production').iterdir():
                path.unlink()

        result = self.run_checker(lost, '--retire', 'KEEP')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len([p for p in self.deployed if p.startswith('scripts/production/')]), 2)
        self.assertEqual(self.kept, [])

    def test_the_preview_says_what_the_sync_will_do_without_doing_it(self):
        def mutate(image_copy, deploy_root):
            self.renamed(image_copy, deploy_root)
            (image_copy / 'scripts/production/new-name.sh').write_text('echo new\n')
            (deploy_root / 'infrastructure/production/compose.yml').write_text('old\n')

        result = self.run_checker(mutate, manifest=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('update 1, add 1, leftovers 2', result.stdout)
        self.assertIn('will move aside before the check: scripts/production/old-name.sh', result.stdout)
        self.assertIn('will move aside when the login service restarts: ' + self.CSS + 'ai.old.css', result.stdout)


class Activation(unittest.TestCase):
    def run_activation(self, failure='', source_file=SOURCE, product='dms', records=None, themes=('pearnly', 'pearnly-ai'),
                       themes_record=None, containers=None, sites=('a.example.test', 'b.example.test'), unfinished=(),
                       fail_site='', lose_site='', uncountable='', long_exit='0', listing='', closed=(), mode_fails=(),
                       mode_ignored=(), state_unread=False, late=(), gone=(), tool=True):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = source_file.read_text().replace('/opt/pearnly', str(root))
            # Only the copied test script skips root identity; production retains it.
            source = source.replace('"$EUID" == 0', '1 == 1')
            (root / 'state').mkdir()
            (root / 'deploy').mkdir()
            # 主机那份 doctype_guard.py 做前后比较（真脚本）；容器里数 DocType 由下面的假 docker 回答
            (root / 'deploy/scripts/production').mkdir(parents=True)
            for name in ('doctype_guard.py', 'doctype-removals.txt'):
                (root / 'deploy/scripts/production' / name).write_text((SOURCE.parent / name).read_text())
            records = records if records is not None else {'active-image.json': [LEGACY_IMAGE]}
            for name, value in records.items():
                (root / 'deploy' / name).write_text(json.dumps(value) + '\n')
            self.records_before = {name: (root / 'deploy' / name).read_bytes() for name in records}
            for theme in themes:
                target = root / 'deploy/infrastructure/keycloak/themes' / theme / 'login/theme.properties'
                target.parent.mkdir(parents=True)
                target.write_text('parent=keycloak\n')
            if themes_record is IsADirectoryError:   # 在、但读不出
                (root / 'state/keycloak-themes.sha256').mkdir()
            elif themes_record is not None:
                (root / 'state/keycloak-themes.sha256').write_text(themes_record + '\n')
            (root / 'secrets').mkdir()
            (root / 'secrets/member-identity.json').write_text('{}')
            script = root / 'activate.sh'
            script.write_text(source)
            mock = '''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['TRACE'], 'a') as f:
    f.write(json.dumps({'args': args, 'image': os.environ.get('PEARNLY_IMAGE'),
                        'program': os.path.basename(sys.argv[0])})+'\\n')
joined = ' '.join(args)
# 迁移前后数 DocType（doctype_guard.py snapshot <站点>）：FAKE_LOSE_SITE 那站迁移后少两个；FAKE_UNCOUNTABLE 那站数不了
if 'snapshot' in args and any(a.endswith('doctype_guard.py') for a in args):
    site = args[-1]
    if os.environ.get('FAKE_UNCOUNTABLE') == site:
        sys.exit(1)
    names = ['DocType', 'ERP Product', 'ERP Stock Entry']
    migrated = json.dumps(['bench', '--site', site, 'migrate'])[1:-1] in open(os.environ['TRACE']).read()
    if os.environ.get('FAKE_LOSE_SITE') == site and migrated:
        names = names[:1]
    print('Linking fresh assets to volume...')
    print('DOCTYPES ' + json.dumps(names))
    sys.exit(0)
# 产品的站点清单（逐站迁移先列站点）与「开户没做完」（站点配置里没有 pearnly_features）
if 'site_config.json' in joined and 'for d in' in joined:
    print('Linking fresh assets to volume...')  # 容器启动时的输出不能混进站点清单（10-28 续做脚本踩过）
    names, how = [s for s in os.environ.get('FAKE_SITES', '').split('\\n') if s], os.environ.get('FAKE_LISTING')
    if 'run' in args:   # 开站前再列的那一次：多出来 / 不见了的站点、第二次读不全
        names = [s for s in names if s not in os.environ['FAKE_GONE'].split()] + os.environ['FAKE_LATE'].split()
        for name in os.environ['FAKE_LATE'].split():
            os.makedirs(os.path.join(os.environ['FAKE_SITES_DIR'], name), exist_ok=True)
            json.dump({'maintenance_mode': 0}, open(os.path.join(os.environ['FAKE_SITES_DIR'], name, 'site_config.json'), 'w'))
        how = {'cut-later': 'cut', 'unreachable-later': 'unreachable'}.get(how)
    if how == 'unreachable':
        sys.exit(1)
    for name in names[:1] if how in ('cut', 'short') else names:
        print('site ' + name)
    if how != 'cut':
        print(f'end {len(names)}')
    sys.exit(1 if how == 'failed' else 0)
if 'pearnly_features' in joined:
    unfinished = [s for s in os.environ.get('FAKE_UNFINISHED', '').split() if s]
    sys.exit(0 if any(s + '/site_config.json' in joined for s in unfinished) else 1)
if os.environ.get('FAIL_SITE') and 'migrate' in args and os.environ['FAIL_SITE'] in args:
    sys.exit(7)
if any(step in args for step in os.environ.get('FAIL_AT', '').split()):
    sys.exit(7)
# 站点的维护状态：site_maintenance.py 经标准输入进来，真的在替身站点目录上跑（只把写配置那一步换成直接写文件）
sites_dir = os.environ['FAKE_SITES_DIR']
if 'env/bin/python - ' in joined:
    if ('close' if ' - on' in joined else 'reopen') in os.environ.get('FAIL_AT', '').split():
        sys.exit(1)
    code, words = sys.stdin.read(), args[-1].split(' - ')[1].split()
    scope = {'__name__': 'site_maintenance'}
    exec(compile(code, 'site_maintenance', 'exec'), scope)
    def write(site, want):
        change = site + '=' + ('on' if want else 'off')
        if change in os.environ['FAKE_MODE_FAILS'].split():
            raise OSError('locked')
        if change not in os.environ['FAKE_MODE_IGNORED'].split():
            json.dump({'maintenance_mode': want}, open(site + '/site_config.json', 'w'))
    sys.exit(scope['main'](words, write=write, folder=sites_dir))
if 'maintenance_mode' in joined:
    if os.environ.get('FAKE_STATE_UNREAD') == 'one':   # 退出 0，但少印了一个站
        print('state', args[-1], 'off')
        sys.exit(0)
    if os.environ.get('FAKE_STATE_UNREAD'):
        sys.exit(1)
    os.execvp('python3', ['python3', '-c', args[args.index('-c') + 1].replace('/home/frappe/frappe-bench/sites', sites_dir), *args[args.index('-c') + 2:]])
# 宿主上现有的维护类容器：{名字: {"labels": "role/group", "top": "进程列表"}}；不在里面的名字按「没有这个容器」处理
containers = json.loads(os.environ.get('FAKE_CONTAINERS') or '{}')
if args[:2] == ['image', 'inspect']:
    print('candidate-sha')
elif args and args[0] == 'inspect' and 'pearnly.role' in ' '.join(args):
    if args[-1] not in containers:
        sys.exit(1)
    if containers[args[-1]]['labels'] == 'unread':
        sys.exit(1)
    print(containers[args[-1]]['labels'], str(containers[args[-1]].get('running', True)).lower())
elif args and args[0] == 'inspect' and 'ExitCode' in joined:
    print(os.environ.get('FAKE_LONG_EXIT', '0'))
elif args and args[0] == 'inspect':
    print('sha256:old-running-image')
elif args and args[0] == 'ps' and any('pearnly-maintenance' in a for a in args):
    if os.environ.get('FAIL_AT') == 'maintenance-list':
        sys.exit(1)
    print('\\n'.join(name for name in containers if f'name=^/{name}$' in args))
elif args and args[0] == 'top':
    if args[1] not in containers or containers[args[1]].get('running') is False or containers[args[1]].get('top') == 'unread':
        sys.exit(1)
    print(containers[args[1]].get('top', 'PID COMMAND\\n4242 /bin/sh -c sleep infinity\\n4251 sleep infinity'))
elif args and args[0] == 'rm' and args[-1] not in containers:
    sys.exit(1)
elif 'ps' in args:
    print('old-web-container')
'''
            for name in ('docker', 'flock', 'mark'):
                target = root / name
                target.write_text(mock)
                target.chmod(0o755)
            if failure == 'publish-record':
                target = root / 'mv'
                target.write_text('#!/bin/sh\nexit 7\n')
                target.chmod(0o755)
            # Capacity is independently tested; replace only this one copied call (traced as `capacity`, to check its order).
            source = source.replace('python3 ' + str(root) + '/deploy/infrastructure/production/capacity.py', 'mark capacity')
            # 宿主 swap 由 ensure-swap.sh 幂等建（要 root、动宿主），测试里不跑，只记下它在哪一步
            source = source.replace('bash ' + str(root) + '/deploy/scripts/production/ensure-swap.sh', 'mark ensure-swap')
            # The deploy-vs-image comparison is tested where it runs (server side); stub it here.
            source = source.replace('python3 ' + str(root) + '/deploy/scripts/production/check-deploy-image.py', 'true')
            source = source.replace('python3 "$root/scripts/production/check-deploy-image.py"', 'true')
            script.write_text(source)
            folder_of_sites = root / 'sites'
            for site in sites:
                (folder_of_sites / site).mkdir(parents=True)
                (folder_of_sites / site / 'site_config.json').write_text(json.dumps({'maintenance_mode': int(site in closed)}))
            (root / 'deploy/scripts/production/site_maintenance.py').write_text(SOURCE.with_name('site_maintenance.py').read_text() if tool else '')
            env = dict(os.environ, PATH=str(root)+os.pathsep+os.environ['PATH'], FAKE_SITES_DIR=str(folder_of_sites), FAKE_LATE=' '.join(late),
                       FAKE_GONE=' '.join(gone), FAKE_MODE_FAILS=' '.join(mode_fails), FAKE_MODE_IGNORED=' '.join(mode_ignored),
                       FAKE_STATE_UNREAD=str(state_unread or ''), TRACE=str(root/'trace'), FAIL_AT=failure, FAKE_CONTAINERS=json.dumps(containers or {}),
                       FAKE_SITES='\n'.join(sites), FAKE_UNFINISHED=' '.join(unfinished), FAIL_SITE=fail_site,
                       FAKE_LOSE_SITE=lose_site, FAKE_UNCOUNTABLE=uncountable, FAKE_LONG_EXIT=long_exit, FAKE_LISTING=listing)
            result = subprocess.run(['bash', str(script), IMAGE, product], env=env,
                                    text=True, capture_output=True, timeout=10)
            trace = [json.loads(line) for line in (root/'trace').read_text().splitlines()]
            self.modes = {path.parent.name: ('off', 'on')[json.loads(path.read_text())['maintenance_mode']]
                          for path in folder_of_sites.glob('*/site_config.json')}
            listed = root / f'state/unfinished-sites-{product}.txt'
            self.unfinished_listed = listed.read_text().split() if listed.exists() else None
            self.records_after = {path.name: path.read_bytes() for path in (root / 'deploy').glob('active-image*.json')}
            self.record_temporaries = list((root / 'deploy').glob('.active-image-*'))
            record = root / 'state/keycloak-themes.sha256'
            self.themes_record = record.read_text().strip() if record.is_file() else None
            return result, trace

    def test_drain_and_old_version_backup_before_migration(self):
        result, trace = self.run_activation()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        find = lambda text: next(i for i, call in enumerate(calls) if text in call)
        self.assertLess(find('python - on'), find('stop -t 130'))
        self.assertLess(find('stop -t 660'), find('backup --with-files'))
        self.assertLess(find('backup --with-files'), find('bench --site a.example.test migrate'))
        self.assertLess(find('bench --site a.example.test migrate'), find('bench --site b.example.test migrate'))
        self.assertEqual(trace[find('backup --with-files')]['image'], 'sha256:old-running-image')
        self.assertLess(find('enable-scheduler'), find('up -d'))
        self.assertLess(find('up -d'), find('python - off'))

    def test_a_long_task_gets_fifteen_minutes_while_the_site_is_still_open(self):
        for product, worker in (('erp', 'erp-masters-worker'), ('cowork', 'cowork-long-worker')):
            with self.subTest(product=product):
                result, trace = self.run_activation(product=product)
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [' '.join(row['args']) for row in trace]
                find = lambda text: next(i for i, call in enumerate(calls) if text in call)
                self.assertLess(find(f'stop -t 900 {worker}'), find('python - on'))
                self.assertNotIn(worker, calls[find('stop -t 660')])
                self.assertLess(find('stop -t 660'), find('up -d'))
                self.assertNotIn('was stopped', result.stderr)
        result, trace = self.run_activation(product='erp', long_exit='137')  # 15 分钟没做完，被强停：照旧继续、说一声
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('erp-masters-worker was still working after 15 minutes', result.stderr)
        _result, trace = self.run_activation(product='dms')
        self.assertFalse([row for row in trace if '900' in row['args']])

    def test_a_failure_before_the_site_closes_starts_the_long_worker_again(self):
        # 站点还开着却没有主档同步 / 对账后台：起回来；起不来就明说要手动起
        for product, worker in (('erp', 'erp-masters-worker'), ('cowork', 'cowork-long-worker')):
            for failure, said in (('close reopen', f'{worker} was started again'), ('900', f'{worker} was started again'),
                                  ('close reopen start', f'{worker} is stopped and could not be started')):
                with self.subTest(product=product, failure=failure):
                    result, trace = self.run_activation(product=product, failure=failure)
                    self.assertNotEqual(result.returncode, 0)
                    calls = [row['args'] for row in trace]
                    self.assertIn(['start', worker], [args[-2:] for args in calls])
                    self.assertFalse(any('migrate' in args or '660' in args for args in calls))
                    self.assertIn(said, result.stderr)
        result, trace = self.run_activation(product='erp', failure='660')  # 关站之后的失败：不起旧后台
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('start' in row['args'] for row in trace))
        self.assertIn('inspect maintenance status', result.stderr)

    @staticmethod
    def maintenance(group, role='maintenance', top=None):
        """ensure_maintenance 建的那种容器：名字 pearnly-maintenance-<组>，标签 pearnly.role / pearnly.group。"""
        container = {'labels': f'{role}/{group}'}
        if top is not None:
            container['top'] = top
        return {f'pearnly-maintenance-{group}': container}

    def order(self, calls):
        """收维护容器 → ensure-swap → 容量检查 → 停机前的维护模式：各自第一次出现的位置。"""
        find = lambda match: next((i for i, call in enumerate(calls) if match(call)), None)
        return (find(lambda call: call[:2] == ['rm', '-fv']),
                find(lambda call: call[:1] == ['ensure-swap']),
                find(lambda call: call[:1] == ['capacity']),
                find(lambda call: 'python - o' in ' '.join(call)))

    def test_leftover_maintenance_container_is_removed_before_swap_and_capacity(self):
        # 开户代理的维护容器跑的是旧镜像、占容量额度：激活时先收掉（持着开户锁），再建 swap、再做容量等待
        for product in ('dms', 'erp', 'cowork'):
            with self.subTest(product=product):
                result, trace = self.run_activation(product=product, containers=self.maintenance(product))
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = [row['args'] for row in trace]
                self.assertIn(['rm', '-fv', f'pearnly-maintenance-{product}'], calls)
                removal, swap, capacity, maintenance_mode = self.order(calls)
                self.assertLess(removal, swap)
                self.assertLess(swap, capacity)
                self.assertLess(capacity, maintenance_mode)
                self.assertEqual(calls[capacity], ['capacity', '--product', product, '--wait-seconds', '600'])
                # 收之前已持有开户代理同一把 provision.lock（此刻没有开户工单在跑）
                self.assertLess(next(i for i, row in enumerate(trace) if row['program'] == 'flock'), removal)
                self.assertEqual([call for call in calls if call[:2] == ['rm', '-fv']],
                                 [['rm', '-fv', f'pearnly-maintenance-{product}']])

    def test_other_groups_maintenance_containers_are_left_alone(self):
        containers = {**self.maintenance('erp'), **self.maintenance('cowork')}
        result, trace = self.run_activation(product='dms', containers=containers)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        self.assertFalse([call for call in calls if call[:1] == ['rm']])
        self.assertFalse([call for call in calls if any(name in call for name in containers)])

    def test_container_in_use_or_not_a_maintenance_container_is_kept(self):
        busy = 'PID COMMAND\n4242 sleep infinity\n5120 /home/frappe/frappe-bench/env/bin/python /run/site-step.py'
        cases = (('running a provisioning step', self.maintenance('dms', top=busy), 'still running a provisioning step'),
                 ('labelled for another group', {'pearnly-maintenance-dms': {'labels': 'maintenance/erp'}},
                  'not a provisioning maintenance container'),
                 ('without the maintenance labels', {'pearnly-maintenance-dms': {'labels': '/'}},
                  'not a provisioning maintenance container'))
        for name, containers, message in cases:
            with self.subTest(case=name):
                result, trace = self.run_activation(product='dms', containers=containers)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, result.stderr)
                calls = [row['args'] for row in trace]
                self.assertFalse([call for call in calls if call[:1] == ['rm']])
                _, swap, capacity, maintenance_mode = self.order(calls)
                self.assertLess(swap, capacity)
                self.assertLess(capacity, maintenance_mode)

    def test_no_leftover_maintenance_container_activates_as_before(self):
        result, trace = self.run_activation(product='dms')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        self.assertFalse([call for call in calls if call[:1] in (['rm'], ['top'])])
        _, swap, capacity, maintenance_mode = self.order(calls)
        self.assertLess(swap, capacity)
        self.assertLess(capacity, maintenance_mode)
        # 收不掉（docker rm 失败）也不能挡住激活：只告警，容量检查照做
        result, trace = self.run_activation('rm', product='dms', containers=self.maintenance('dms'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('could not be removed', result.stderr)
        self.assertIsNotNone(self.order([row['args'] for row in trace])[2])

    def test_warmup_runs_after_reopening_and_cannot_fail_activation(self):
        result, trace = self.run_activation(product='cowork')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        find = lambda text: next(i for i, call in enumerate(calls) if text in call)
        self.assertLess(find('python - off'), find('pearnly_core.desk.warmup.run'))
        self.assertIn('run --rm --no-deps cowork-web bench --site all execute', calls[find('warmup.run')])
        result, _ = self.run_activation('pearnly_core.desk.warmup.run', product='cowork')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Desk warm-up failed', result.stderr)
        self.assertEqual(json.loads(self.records_after['active-image-cowork.json']), [IMAGE])

    def test_cowork_backfills_result_views_detached_after_reopening(self):
        result, trace = self.run_activation(product='cowork')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        backfill = next(i for i, call in enumerate(calls) if 'view_store.backfill' in call)
        self.assertLess(next(i for i, call in enumerate(calls) if 'python - off' in call), backfill)
        self.assertIn('run -d --rm --no-deps cowork-worker', calls[backfill])
        result, trace = self.run_activation(product='erp')
        self.assertFalse(any('view_store.backfill' in ' '.join(row['args']) for row in trace))
        result, _ = self.run_activation('pearnly_cowork.recon_center.view_store.backfill', product='cowork')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('stale views refresh in the background', result.stderr)

    def test_migration_failure_keeps_maintenance_and_workers_stopped(self):
        result, trace = self.run_activation('migrate')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('inspect maintenance status, migration and backups', result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        self.assertFalse(any('python - off' in call or 'up -d' in call for call in calls))
        self.assertFalse(any('start' in row['args'] for row in trace))

    def test_doctypes_are_counted_before_and_after_each_site_migration(self):
        result, trace = self.run_activation()
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = []
        for row in trace:
            args = row['args']
            if 'snapshot' in args:
                steps.append('count ' + args[-1])
            elif 'migrate' in args and '--site' in args:
                steps.append('migrate ' + args[args.index('--site') + 1])
        self.assertEqual(steps, ['count a.example.test', 'migrate a.example.test', 'count a.example.test',
                                 'count b.example.test', 'migrate b.example.test', 'count b.example.test'])
        self.assertIn('DocTypes kept', result.stdout)

    def test_lost_doctypes_stop_the_activation_with_maintenance_kept(self):
        result, trace = self.run_activation(lose_site='a.example.test')
        self.assertNotEqual(result.returncode, 0)
        calls = [' '.join(row['args']) for row in trace]
        self.assertIn('2 DocTypes disappeared during migration', result.stderr)
        self.assertIn('ERP Product, ERP Stock Entry', result.stderr)
        self.assertIn('a.example.test: DocTypes disappeared', result.stderr)
        self.assertFalse(any('b.example.test migrate' in call for call in calls))
        self.assertFalse(any('python - off' in call for call in calls))
        self.assertFalse(any('up -d' in call for call in calls))

    def test_uncountable_site_stops_unless_its_provisioning_is_unfinished(self):
        result, trace = self.run_activation(uncountable='a.example.test')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('could not count DocTypes before migrating', result.stderr)
        self.assertFalse(any('migrate' in row['args'] for row in trace))
        result, trace = self.run_activation(uncountable='a.example.test', unfinished=('a.example.test',))
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        self.assertTrue(any('bench --site b.example.test migrate' in call for call in calls))

    def test_unfinished_site_migration_failure_does_not_stop_other_sites(self):
        """10-28 发布：开户卡在半路的新租户（站点配置里还没有 pearnly_features）迁移失败，不能拖着已开户的站点停在维护里。"""
        sites = ('a.example.test', 'half.example.test', 'c.example.test')
        result, trace = self.run_activation(product='erp', sites=sites, unfinished=('half.example.test',), fail_site='half.example.test')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        for site in sites:
            self.assertTrue(any(f'bench --site {site} migrate' in call for call in calls), site)
        self.assertTrue(any('up -d' in call for call in calls))
        self.assertTrue(any('python - off' in call for call in calls))
        self.assertIn('half.example.test: provisioning is unfinished', result.stderr)
        self.assertEqual(self.unfinished_listed, ['half.example.test'])

    def test_provisioned_site_migration_failure_still_stops_the_activation(self):
        sites = ('a.example.test', 'b.example.test', 'c.example.test')
        result, trace = self.run_activation(product='erp', sites=sites, fail_site='b.example.test')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('b.example.test: migration failed', result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        self.assertFalse(any('c.example.test migrate' in call for call in calls))
        self.assertFalse(any('python - off' in call or 'up -d' in call for call in calls))

    def test_a_site_list_that_is_not_complete_stops_before_anything_is_touched(self):
        # D-249：最后开站是 --site all，清单漏一个就是没迁移也照样开放；要在停后台、关站之前就停
        for product, given in (('erp', {'sites': ()}), ('cowork', {'listing': 'cut'}), ('dms', {'listing': 'short'}), ('erp', {'listing': 'failed'}),
                               ('cowork', {'listing': 'unreachable'}), ('dms', {'sites': ('a.example.test', 'Odd_Name')})):
            with self.subTest(product=product, given=given):
                result, trace = self.run_activation(product=product, **given)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('no site was changed', result.stderr)
                calls = [' '.join(row['args']) for row in trace]
                self.assertFalse([c for c in calls if ' stop ' in c or 'python - o' in c or ' run ' in c or 'migrate' in c or ' up ' in c])

    def test_the_listing_command_itself_names_every_site_and_counts_them(self):
        # 上面的替身不跑这段 shell，这里在真目录上跑一遍
        command = re.search(r"^list_command='(.*?)'$", SOURCE.read_text(), re.M).group(1)
        with tempfile.TemporaryDirectory() as folder:
            command = command.replace('/home/frappe/frappe-bench/sites', folder)
            run = lambda: subprocess.run(['sh', '-c', command], text=True, capture_output=True)
            self.assertEqual(run().stdout.split('\n'), ['end 0', ''])
            for name in ('a.example.test', 'Odd_Name', 'assets', 'b.example.test'):
                (Path(folder) / name).mkdir()
                if name != 'assets':
                    (Path(folder) / name / 'site_config.json').write_text('{}')
            self.assertEqual(sorted(run().stdout.split('\n')), ['', 'end 3', 'site Odd_Name', 'site a.example.test', 'site b.example.test'])
        self.assertNotEqual(run().returncode, 0)

    def test_the_site_list_is_read_in_the_running_container_before_the_site_closes(self):
        for product in ('erp', 'cowork', 'dms'):
            result, trace = self.run_activation(product=product)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = [' '.join(row['args']) for row in trace]
            listed = [i for i, c in enumerate(calls) if 'for d in' in c]
            self.assertEqual(len(listed), 2)
            # 第二次在迁移之后、开站之前，用新镜像的一次性容器
            self.assertIn(f'run --rm --no-deps -T {product}-web', calls[listed[1]])
            self.assertLess(max(i for i, c in enumerate(calls) if c.endswith(' migrate')), listed[1])
            self.assertLess(listed[1], next(i for i, c in enumerate(calls) if 'enable-scheduler' in c))
            self.assertIn(f'exec -T {product}-web', calls[listed[0]])
            self.assertLess(listed[0], next(i for i, c in enumerate(calls) if ' stop ' in c or 'python - o' in c))
            self.assertEqual([c.split('--site ')[1].split()[0] for c in calls if c.endswith(' migrate')], ['a.example.test', 'b.example.test'])

    THREE = ('a.example.test', 'b.example.test', 'c.example.test')

    @staticmethod
    def mode_calls(trace, state):
        return [row['args'][-1].split(f' - {state} ')[1].split() for row in trace if f'python - {state} ' in row['args'][-1]]

    def test_every_product_service_of_compose_is_started_by_the_activation(self):
        # 回读按 compose 里的名单要求每个服务都在跑（deploy-readback.sh）：激活不起的服务写进 compose 会让回读报问题
        compose = (SOURCE.parents[2] / 'infrastructure/production/compose.yml').read_text()
        named = re.findall(r'^  ((?:erp|cowork|dms)-[a-z-]+):$', compose, re.M)
        self.assertEqual(sorted(named), sorted(s for p in ('erp', 'cowork', 'dms') for s in activated_services(p)))

    def test_every_site_is_closed_before_anything_stops_and_reopened_after_the_new_version_is_up(self):
        # D-251：`--site all` 只关排第一的站点，别的站在停网页之前一直开着
        for product in ('erp', 'cowork', 'dms'):
            with self.subTest(product=product):
                result, trace = self.run_activation(product=product, sites=self.THREE)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((self.mode_calls(trace, 'on'), self.mode_calls(trace, 'off')), ([list(self.THREE)],) * 2)
                self.assertEqual(set(self.modes.values()), {'off'})
                calls = [' '.join(row['args']) for row in trace]
                at = lambda text: [i for i, c in enumerate(calls) if text in c]
                self.assertLess(at('python - on')[-1], at('stop -t 30')[0])
                order = [at('stop -t 660')[0], at('backup --with-files')[0], at(' migrate')[0], at(' migrate')[-1], at('enable-scheduler')[0],
                         at('--force-recreate')[0], at('python - off')[0]]
                self.assertEqual(order, sorted(order))
                self.assertFalse(at('set-maintenance-mode'))

    def test_a_site_that_does_not_close_opens_the_others_again_and_nothing_is_touched(self):
        for given in ({'mode_fails': ('b.example.test=on',)}, {'mode_ignored': ('c.example.test=on',)}, {'failure': 'close'}):
            for product in ('erp', 'dms'):
                with self.subTest(given=given, product=product):
                    result, trace = self.run_activation(product=product, sites=self.THREE, **given)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(set(self.modes.values()), {'off'})
                    calls = [' '.join(row['args']) for row in trace]
                    self.assertFalse([c for c in calls if 'backup' in c or 'migrate' in c or 'stop -t 30' in c or ' up ' in c])
                    self.assertIn('every site is as it was', result.stderr)
                    self.assertEqual(any(c.endswith('start erp-masters-worker') for c in calls), product == 'erp')

    def test_a_site_that_cannot_be_opened_again_is_named(self):
        result, _ = self.run_activation(sites=self.THREE, mode_fails=('b.example.test=on', 'a.example.test=off'))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not every site was reopened', result.stderr)
        self.assertIn('wrong a.example.test', result.stdout)
        self.assertEqual(self.modes, {'a.example.test': 'on', 'b.example.test': 'off', 'c.example.test': 'off'})
        self.assertNotIn('every site is as it was', result.stderr)

    def test_a_site_already_in_maintenance_is_not_opened_by_a_failed_close(self):
        # 上次激活停在半路、还没迁移完的站：这次关站出错时不能顺手把它开放
        result, trace = self.run_activation(sites=self.THREE, closed=('a.example.test',), mode_fails=('c.example.test=on',))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.modes, {'a.example.test': 'on', 'b.example.test': 'off', 'c.example.test': 'off'})
        self.assertIn('every site is as it was', result.stderr)
        result, trace = self.run_activation(sites=self.THREE, closed=self.THREE, failure='close')   # 全都已在维护里：一个也不开
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((set(self.modes.values()), self.mode_calls(trace, 'off')), ({'on'}, []))
        self.assertIn('already in maintenance', result.stderr)
        result, _ = self.run_activation(sites=self.THREE, closed=('a.example.test',))   # 走完的照样全部开放
        self.assertEqual((result.returncode, set(self.modes.values())), (0, {'off'}), result.stderr)

    def test_undoing_goes_on_to_the_end_when_it_cannot_even_print_and_never_carries_on(self):
        # 磁盘满时连提示都写不出去：站点照样开回、长任务后台照样起回，然后退出，不接着激活
        source = SOURCE.read_text().replace("printf 'Activation failed before anything was migrated; every site", "false 'Activation failed before anything was migrated; every site")
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / 'activate-product.sh'
            script.write_text(source)
            result, trace = self.run_activation(product='erp', failure='close', source_file=script)
        self.assertEqual(result.returncode, 1)
        self.assertIn(['start', 'erp-masters-worker'], [row['args'][-2:] for row in trace])
        self.assertFalse([row for row in trace if {'backup', 'migrate', 'up', '660'} & set(row['args'])])

    def test_unreadable_maintenance_state_stops_before_anything_is_touched(self):
        for how in (True, 'one'):
            result, trace = self.run_activation(product='erp', state_unread=how)
            self.assertEqual(result.returncode, 1)
            self.assertIn('no service was stopped and no site was changed', result.stderr)
            self.assertFalse([row for row in trace if 'stop' in row['args'] or 'python - o' in row['args'][-1]])
        result, trace = self.run_activation(tool=False)   # 共用的那份没同步过来：同样在动手之前停
        self.assertEqual(result.returncode, 1)
        self.assertIn('site_maintenance.py is missing', result.stderr)
        self.assertFalse([row for row in trace if 'stop' in row['args']])

    def test_a_site_that_does_not_reopen_does_not_hold_the_others_and_fails_the_activation(self):
        for given in ({'mode_fails': ('b.example.test=off',)}, {'mode_ignored': ('b.example.test=off',)}):
            with self.subTest(given=given):
                result, trace = self.run_activation(product='erp', sites=self.THREE, **given)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.modes, {'a.example.test': 'off', 'b.example.test': 'on', 'c.example.test': 'off'})
                self.assertIn('wrong b.example.test', result.stdout)
                self.assertIn('not every site was reopened', result.stderr)
                self.assertNotIn('activated with verified image', result.stdout)
                self.assertEqual(len(self.mode_calls(trace, 'off')), 2, 'tried twice')
                self.assertNotIn('active-image-erp.json', self.records_after)

    def test_sites_that_changed_during_the_activation(self):
        # 留着没杀的开户步骤在读清单之后建了站：没迁移过。开户没做完的留给开户重试，别的一律停在维护里
        late = ('late.example.test',)
        result, trace = self.run_activation(late=late, unfinished=late)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.unfinished_listed, list(late))
        self.assertEqual(set(self.modes.values()), {'off'})
        for given, said in (({'late': late}, 'late.example.test appeared during the activation'), ({'gone': ('b.example.test',)}, 'b.example.test disappeared'),
                            ({'listing': 'cut-later'}, 'again before reopening'), ({'listing': 'unreachable-later'}, 'again before reopening')):
            with self.subTest(given=given):
                result, trace = self.run_activation(**given)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(said, result.stderr)
                self.assertIn('inspect maintenance status', result.stderr)
                self.assertEqual({self.modes[s] for s in ('a.example.test', 'b.example.test')}, {'on'})
                self.assertFalse([row for row in trace if 'up' in row['args'] or 'enable-scheduler' in row['args']])

    def test_the_reader_itself_tells_the_state_of_each_site(self):
        reader = re.search(r"^maintenance_reader='(.*?)'$", SOURCE.read_text(), re.M | re.S).group(1)
        with tempfile.TemporaryDirectory() as folder:
            for name, config in (('a.example.test', '{"maintenance_mode": 1}'), ('b.example.test', '{"maintenance_mode": 0}'), ('c.example.test', '{}'), ('d.example.test', '{')):
                (Path(folder) / name).mkdir()
                (Path(folder) / name / 'site_config.json').write_text(config)
            run = lambda *names: subprocess.run(['python3', '-c', reader.replace('/home/frappe/frappe-bench/sites', folder), *names], text=True, capture_output=True)
            self.assertEqual(run(*self.THREE).stdout, 'state a.example.test on\nstate b.example.test off\nstate c.example.test off\n')
            self.assertNotEqual(run('d.example.test').returncode, 0)

    def test_an_unreadable_provisioning_container_stops_before_anything_is_touched(self):
        # D-250：进程表读不出就删，会把跑到一半的开户步骤杀掉
        for given in ({'failure': 'maintenance-list'}, {'containers': {'pearnly-maintenance-dms': {'labels': 'unread'}}},
                      {'containers': self.maintenance('dms', top='unread')}):
            with self.subTest(given=given):
                result, trace = self.run_activation(**given)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('no service was stopped', result.stderr)
                self.assertFalse([row for row in trace if {'rm', 'stop'} & set(row['args']) or 'python - o' in row['args'][-1]])
        stopped = {'pearnly-maintenance-dms': {'labels': 'maintenance/dms', 'running': False}}   # 停着的容器没有进程表：照旧收掉
        result, trace = self.run_activation(containers=stopped)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(['rm', '-fv', 'pearnly-maintenance-dms'], [row['args'] for row in trace])

    def test_backup_failure_cannot_start_migration(self):
        result, trace = self.run_activation('backup')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('migrate' in row['args'] for row in trace))

    def test_dms_sync_is_drained_configured_and_recreated(self):
        result, trace = self.run_activation()
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        drain = next(i for i, args in enumerate(calls) if '660' in args and 'stop' in args)
        configure = next(i for i, args in enumerate(calls) if any('configure-dms-runtime.py' in arg for arg in args))
        migrate = next(i for i, args in enumerate(calls) if 'migrate' in args)
        start = next(i for i, args in enumerate(calls) if 'up' in args)
        self.assertIn('dms-sync-worker', calls[drain])
        self.assertIn('dms-sync-worker', calls[start])
        self.assertLess(drain, configure)
        self.assertLess(configure, migrate)
        self.assertLess(migrate, start)

    def test_cowork_reconciliation_lane_is_drained_and_recreated(self):
        result, trace = self.run_activation(product='cowork')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        drain = next(i for i, args in enumerate(calls) if '900' in args and 'stop' in args)
        start = next(i for i, args in enumerate(calls) if 'up' in args)
        self.assertIn('cowork-long-worker', calls[drain])
        self.assertIn('cowork-long-worker', calls[start])

    def test_erp_masters_lane_is_drained_and_recreated(self):
        result, trace = self.run_activation(product='erp')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        drain = next(i for i, args in enumerate(calls) if '900' in args and 'stop' in args)
        start = next(i for i, args in enumerate(calls) if 'up' in args)
        self.assertIn('erp-masters-worker', calls[drain])
        self.assertIn('erp-masters-worker', calls[start])
        for product in ('dms', 'cowork'):
            result, trace = self.run_activation(product=product)
            self.assertFalse(any('erp-masters-worker' in row['args'] for row in trace), product)

    def test_other_products_do_not_get_dms_queue_or_tick_changes(self):
        for product in ('erp', 'cowork'):
            with self.subTest(product=product):
                result, trace = self.run_activation(product=product)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(any('dms-sync-worker' in row['args'] or
                    any('configure-dms-runtime.py' in arg for arg in row['args']) for row in trace))

    def test_erp_tick_is_configured_before_migration_and_only_for_erp(self):
        def configured(trace):
            return [i for i, row in enumerate(trace) if any('configure-erp-runtime.py' in arg for arg in row['args'])]
        result, trace = self.run_activation(product='erp')
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [row['args'] for row in trace]
        migrate = next(i for i, args in enumerate(calls) if 'migrate' in args)
        self.assertEqual(len(configured(trace)), 1)
        self.assertLess(configured(trace)[0], migrate)
        for product in ('dms', 'cowork'):
            with self.subTest(product=product):
                result, trace = self.run_activation(product=product)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(configured(trace), [])

    def test_activation_pins_only_selected_product_and_preserves_other_versions(self):
        for product in ('erp', 'dms', 'cowork'):
            with self.subTest(product=product):
                records = {'active-image.json': [LEGACY_IMAGE],
                           'active-image-erp.json': [LEGACY_IMAGE],
                           'active-image-dms.json': [DMS_IMAGE],
                           'active-image-cowork.json': [COWORK_IMAGE]}
                result, trace = self.run_activation(product=product, records=records)
                self.assertEqual(result.returncode, 0, result.stderr)
                selected = f'active-image-{product}.json'
                self.assertEqual(json.loads(self.records_after[selected]), [IMAGE])
                for name in records:
                    if name != selected:
                        self.assertEqual(self.records_after[name], self.records_before[name], name)
                self.assertEqual(self.record_temporaries, [])
                recreate = [row['args'] for row in trace if '--force-recreate' in row['args']]
                self.assertEqual(len(recreate), 1)
                self.assertEqual(recreate[0][recreate[0].index('up'):],
                                 ['up', '-d', '--no-deps', '--force-recreate',
                                  *activated_services(product)])

    def test_first_product_activation_keeps_legacy_fallback(self):
        result, _ = self.run_activation(product='erp')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.records_after['active-image.json'], self.records_before['active-image.json'])
        self.assertEqual(json.loads(self.records_after['active-image-erp.json']), [IMAGE])
        self.assertEqual(set(self.records_after), {'active-image.json', 'active-image-erp.json'})

    def test_failed_activation_does_not_publish_new_product_pin(self):
        for failure in ('backup', 'migrate', 'enable-scheduler', '--force-recreate', 'reopen', 'publish-record'):
            for already_pinned in (False, True):
                with self.subTest(failure=failure, already_pinned=already_pinned):
                    records = {'active-image.json': [LEGACY_IMAGE], 'active-image-dms.json': [DMS_IMAGE]}
                    if already_pinned:
                        records['active-image-erp.json'] = [LEGACY_IMAGE]
                    result, _ = self.run_activation(failure, product='erp', records=records)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.records_after, self.records_before)
                    self.assertEqual(self.record_temporaries, [])



class SiteMaintenance(unittest.TestCase):
    """关站开站共用的那一份（site_maintenance.py，退版脚本也用它）：真目录上跑，只把写配置换成直接写文件。"""

    def run_tool(self, *words, sites=('a.example.test', 'b.example.test'), fails=(), broken=()):
        scope = {'__name__': 'site_maintenance'}
        exec(compile(SOURCE.with_name('site_maintenance.py').read_text(), 'site_maintenance', 'exec'), scope)

        def write(site, want):
            if site in fails:
                raise OSError('locked')
            if site not in broken:
                (Path(site) / 'site_config.json').write_text(json.dumps({'maintenance_mode': want}))

        before, out = os.getcwd(), io.StringIO()
        with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            os.chdir(folder)
            try:
                Path('assets').mkdir()
                for site in sites:
                    Path(site).mkdir()
                    (Path(site) / 'site_config.json').write_text('{' if site in broken else '{}')
                os.chdir('/')   # 从别的目录起也行：它自己进站点目录
                code = scope['main'](list(words), write=write, folder=folder)
                os.chdir(folder)
                self.written = {s: (Path(s) / 'site_config.json').read_text() for s in sites}
            finally:
                os.chdir(before)
        return code, out.getvalue()

    def test_every_site_is_written_and_read_back(self):
        for words in (('on',), ('on', 'b.example.test', 'a.example.test')):
            self.assertEqual(self.run_tool(*words), (0, 'site a.example.test on\nsite b.example.test on\nok 2\n'))
        self.assertEqual(self.run_tool('off')[0], 0)

    def test_one_site_that_cannot_be_changed_or_read_is_named_and_the_others_are_done(self):
        code, out = self.run_tool('on', fails=('a.example.test',))
        self.assertEqual((code, out.splitlines()[-1]), (1, 'wrong a.example.test'))
        self.assertIn('1', self.written['b.example.test'])
        code, out = self.run_tool('off', broken=('b.example.test',))
        self.assertEqual((code, out.splitlines()[-1]), (1, 'wrong b.example.test'))
        self.assertIn('site b.example.test unreadable', out)

    def test_without_the_sites_directory_nothing_is_changed(self):
        scope = {'__name__': 'site_maintenance'}
        exec(compile(SOURCE.with_name('site_maintenance.py').read_text(), 'site_maintenance', 'exec'), scope)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual(scope['main'](['on'], write=self.fail, folder='/no/such/sites'), 2)
        self.assertIn('nothing was changed', said.getvalue())

    def test_reopening_only_touches_the_listed_sites_and_is_not_held_by_one_that_changed(self):
        code, out = self.run_tool('off', 'a.example.test')   # 目录里多一个：不碰它，照开
        self.assertEqual((code, out.splitlines()[-1]), (0, 'ok 1'))
        self.assertIn('only here b.example.test', out)
        self.assertEqual(self.written['b.example.test'], '{}')
        code, out = self.run_tool('off', 'a.example.test', 'gone.example.test', sites=('a.example.test',))
        self.assertEqual((code, out.splitlines()[-1]), (1, 'wrong gone.example.test'))
        self.assertIn('0', self.written['a.example.test'])

    def test_closing_with_a_list_that_differs_from_the_directory_changes_nothing(self):
        for words, sites in ((('on', 'a.example.test'), ('a.example.test', 'b.example.test')),
                             (('on', 'a.example.test', 'b.example.test'), ('a.example.test',)), (('on',), ()), (('off', 'a.example.test'), ()), (('maybe',), ('a.example.test',)), ((), ())):
            with self.subTest(words=words, sites=sites):
                self.assertEqual(self.run_tool(*words, sites=sites)[0], 2)
                self.assertEqual(set(self.written.values()) - {'{}'}, set())


class FoundationActivation(unittest.TestCase):
    run_activation = Activation.run_activation

    def test_private_rpc_drains_and_backs_up_before_bootstrap_and_migration(self):
        result, trace = self.run_activation(source_file=SOURCE.with_name('activate-foundation.sh'))
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        find = lambda text: next(i for i, call in enumerate(calls) if text in call)
        self.assertLess(find('stop -t 130 billing-web'), find('backup --with-files'))
        self.assertEqual(trace[find('backup --with-files')]['image'], 'sha256:old-running-image')
        self.assertLess(find('backup --with-files'), find('/run/bootstrap-billing.py'))
        self.assertLess(find('bench --site billing.internal migrate'), find('up -d --no-deps billing-web'))
        # 这两个站没有定时进程：日志清理每次激活跑一次，在计费服务起来之后，不拖长停的那一段
        self.assertLess(find('up -d --no-deps billing-web'), find('log_settings.run_log_clean_up'))
        # billing 没有后台进程：迁移不排网站搜索索引任务（否则永远滞留在共用队列）
        self.assertIn('--skip-search-index', calls[find('bench --site billing.internal migrate')])

    def test_missing_login_theme_stops_before_keycloak_is_touched(self):
        """主题目录空着 Keycloak 会悄悄用默认登录页（2026-10-11 pearnly-ai）：缺了就不激活。"""
        result, trace = self.run_activation(source_file=SOURCE.with_name('activate-foundation.sh'), themes=('pearnly',))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('login theme pearnly-ai is missing', result.stderr)
        self.assertFalse(any('keycloak' in row['args'] and 'up' in row['args'] for row in trace))

    def test_keycloak_restarts_only_when_the_themes_changed(self):
        script = SOURCE.with_name('activate-foundation.sh')
        result, trace = self.run_activation(source_file=script)  # 第一次：只记下
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any('restart' in row['args'] for row in trace))
        digest = self.themes_record
        self.assertRegex(digest, r'^[0-9a-f]{64}$')
        result, trace = self.run_activation(source_file=script, themes_record=digest)  # 没变：不重启
        self.assertFalse(any('restart' in row['args'] for row in trace))
        result, trace = self.run_activation(source_file=script, themes_record='0' * 64)  # 变了：清压缩缓存再重启
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [' '.join(row['args']) for row in trace]
        find = lambda text: next(i for i, call in enumerate(calls) if text in call)
        self.assertLess(find('rm -rf /opt/keycloak/data/tmp/kc-gzip-cache'), find('restart keycloak'))
        self.assertEqual(self.themes_record, digest)

    def test_an_unreadable_theme_record_stops_before_anything_and_an_empty_one_restarts(self):
        script = SOURCE.with_name('activate-foundation.sh')
        result, trace = self.run_activation(source_file=script, themes_record=IsADirectoryError)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('nothing was stopped', result.stderr)
        self.assertFalse([row for row in trace if {'stop', 'up', 'run'} & set(row['args'])])
        result, trace = self.run_activation(source_file=script, themes_record='')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any('restart' in row['args'] for row in trace))

    def test_failed_log_clean_up_does_not_stop_the_activation(self):
        clean_up = 'frappe.core.doctype.log_settings.log_settings.run_log_clean_up'
        result, trace = self.run_activation(clean_up, SOURCE.with_name('activate-foundation.sh'))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Log clean-up of the billing sites failed', result.stderr)
        self.assertTrue(any('up -d --no-deps billing-web' in ' '.join(row['args']) for row in trace))

    def test_failed_backup_or_migration_never_reopens_private_endpoint(self):
        for failure in ('backup', 'migrate'):
            with self.subTest(failure=failure):
                result, trace = self.run_activation(failure, SOURCE.with_name('activate-foundation.sh'))
                self.assertNotEqual(result.returncode, 0)
                calls = [' '.join(row['args']) for row in trace]
                self.assertFalse(any('up -d --no-deps billing-web' in call for call in calls))
                if failure == 'backup':
                    self.assertFalse(any('migrate' in row['args'] for row in trace))


if __name__ == '__main__':
    unittest.main()
