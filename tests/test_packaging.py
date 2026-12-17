"""Contract tests for the installation packaging: the pieces must agree with each other and with the code."""
import json
import re
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SCRIPTS = [REPO_ROOT / 'packaging' / 'linux' / 'install.sh', REPO_ROOT / 'packaging' / 'proxmox' / 'create-lxc.sh', REPO_ROOT / 'ipxe' / 'build-ipxe.sh']


def code_variables():
    """Every OLLY_PXE_* environment variable the program reads."""
    names = set()
    for path in [REPO_ROOT / 'olly_pxe.py', *(REPO_ROOT / 'ollypxe').rglob('*.py')]:
        names.update(re.findall(r"""(?:getenv|environ\.get|mode)\(\s*['"](OLLY_PXE_[A-Z_]+)['"]""", path.read_text()))
    return names


class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.compose = (REPO_ROOT / 'docker-compose.yml').read_text()
        cls.image = re.search(r'\$\{OLLY_PXE_IMAGE:-([^}]+)\}', cls.compose).group(1)
        cls.install = SCRIPTS[0].read_text()
        cls.release = (REPO_ROOT / '.github' / 'workflows' / 'release.yml').read_text()

    def test_scripts_are_valid_bash_and_executable(self):
        for script in SCRIPTS:
            with self.subTest(script=script.name):
                self.assertTrue(script.stat().st_mode & 0o111, 'must be executable')
                self.assertEqual(subprocess.run(['bash', '-n', str(script)], capture_output=True, text=True).returncode, 0)

    @unittest.skipUnless(shutil.which('shellcheck'), 'shellcheck not installed')
    def test_scripts_pass_shellcheck(self):
        result = subprocess.run(['shellcheck', *map(str, SCRIPTS)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_installers_explain_themselves_without_root(self):
        for script in SCRIPTS[:2]:
            result = subprocess.run(['bash', str(script), '--help'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, script.name)
            self.assertIn('--', result.stdout)
        refused = subprocess.run(['bash', str(SCRIPTS[0]), '--bogus'], capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0)

    def test_proxmox_dry_run_creates_an_unprivileged_container_and_installs_in_it(self):
        result = subprocess.run(['bash', str(SCRIPTS[1]), '--dry-run', '--ctid', '210', '--ip', '192.0.2.50/24', '--gateway', '192.0.2.1'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        out = result.stdout
        self.assertIn('--unprivileged 1', out)
        self.assertIn('192.0.2.50/24', out)
        self.assertRegex(out, r'pct exec 210 .*install\.sh')
        rejected = subprocess.run(['bash', str(SCRIPTS[1]), '--dry-run', '--ip', '192.0.2.50/24'], capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0, 'a fixed address without a gateway must be refused')

    def test_installer_sets_only_variables_the_program_understands(self):
        known = code_variables()
        for name in sorted(set(re.findall(r'(OLLY_PXE_[A-Z_]+)=', self.install)) - {'OLLY_PXE_SRC', 'OLLY_PXE_BOOT_FILES', 'OLLY_PXE_VERSION', 'OLLY_PXE_REPO'}):
            self.assertIn(name, known, f'install.sh sets {name}, which the program never reads')

    def test_installer_downloads_only_files_the_release_publishes(self):
        fetched = set(re.findall(r'^\s*fetch (\S+) ', self.install, re.M))
        self.assertTrue(fetched)
        for name in fetched:
            self.assertTrue(name in self.release or f'dist/{name}' in self.release, f'release.yml does not produce {name}')
        self.assertIn('sha256sum', self.release)
        self.assertIn('install.sh', self.release)
        self.assertIn('create-lxc.sh', self.release)

    def test_compose_variables_are_read_by_the_program(self):
        known = code_variables()
        for name in set(re.findall(r'^\s+(OLLY_PXE_[A-Z_]+):\s', self.compose, re.M)):
            self.assertIn(name, known, f'docker-compose.yml sets {name}, which the program never reads')

    def test_oidc_variables_are_documented_and_consumed(self):
        oidc = {'OLLY_PXE_OIDC_ISSUER', 'OLLY_PXE_OIDC_CLIENT_ID', 'OLLY_PXE_OIDC_CLIENT_SECRET', 'OLLY_PXE_OIDC_SCOPES', 'OLLY_PXE_OIDC_ADMIN_GROUP'}
        self.assertEqual({name for name in code_variables() if name.startswith('OLLY_PXE_OIDC_')}, oidc)
        readme = (REPO_ROOT / 'README.md').read_text()
        for name in sorted(oidc):
            self.assertIn(f'`{name}`', readme, f'{name} needs a row in the README configuration table')
        for file in ('docker-compose.yml', 'docker-compose.split.yml'):
            text = (REPO_ROOT / file).read_text()
            for name in sorted(oidc):
                self.assertIn(f'{name}: "${{{name}:-', text, f'{file} must pass {name} with a default')

    def test_unraid_template_matches_compose(self):
        root = ET.parse(REPO_ROOT / 'packaging' / 'unraid' / 'olly-pxe.xml').getroot()
        self.assertEqual(root.findtext('Repository'), self.image)
        self.assertIn('16001', root.findtext('WebUI'))
        self.assertEqual(root.findtext('Network'), 'br0', 'needs its own IP: Unraid already uses TCP 445')
        self.assertIn('--cap-add=NET_ADMIN', root.findtext('ExtraParams'))
        targets = {c.get('Target'): c for c in root.findall('Config')}
        self.assertEqual({'/var/lib/olly-pxe', '/mnt/isos'}, {t for t in targets if t.startswith('/')})
        known = code_variables()
        for target in targets:
            if not target.startswith('/'):
                self.assertIn(target, known)
        self.assertEqual(targets['OLLY_PXE_PROXY_DHCP'].text, 'off', 'proxy-DHCP must be opt-in')

    def test_portainer_template_points_at_the_compose_file(self):
        data = json.loads((REPO_ROOT / 'packaging' / 'portainer' / 'templates.json').read_text())
        self.assertEqual(data['version'], '3')
        template = data['templates'][0]
        self.assertEqual(template['type'], 3, 'type 3 is a compose stack from a repository')
        self.assertTrue((REPO_ROOT / template['repository']['stackfile']).is_file())
        self.assertEqual(template['platform'], 'linux')
        known = code_variables()
        for variable in template['env']:
            self.assertIn(variable['name'], known)
            self.assertIn('${' + variable['name'], self.compose, 'the stack must actually consume this variable')
        proxy = next(v for v in template['env'] if v['name'] == 'OLLY_PXE_PROXY_DHCP')
        self.assertEqual([o['value'] for o in proxy['select'] if o.get('default')], ['off'])

    def test_release_workflow_builds_multi_arch_with_provenance(self):
        self.assertIn('linux/amd64,linux/arm64', self.release)
        self.assertIn('provenance', self.release)
        self.assertIn('sbom: true', self.release)
        self.assertIn('ghcr.io/${{ github.repository }}', self.release)
        self.assertIn('python -m unittest', self.release, 'releases are gated on the tests')

    def test_release_tag_must_match_version_file(self):
        self.assertIn('test "v$(cat VERSION)" = "$GITHUB_REF_NAME"', self.release)
        self.assertIn('olly_pxe.py VERSION ollypxe', self.release)
        self.assertEqual(self.image, 'ghcr.io/daniellog/ollypxe:latest')

    def test_version_file_is_semver_and_shipped_everywhere(self):
        version = (REPO_ROOT / 'VERSION').read_text().strip()
        self.assertRegex(version, r'^\d+\.\d+\.\d+$')
        self.assertIn('VERSION', self.install)
        self.assertIn('COPY olly_pxe.py VERSION', (REPO_ROOT / 'Dockerfile').read_text())
        from ollypxe.version import read_version
        with mock.patch.dict('os.environ', {'OLLY_PXE_VERSION': ''}):
            self.assertEqual(read_version(), version)
        with mock.patch.dict('os.environ', {'OLLY_PXE_VERSION': 'v1.2.3'}):
            self.assertEqual(read_version(), '1.2.3')
        with mock.patch.dict('os.environ', {'OLLY_PXE_VERSION': 'dev'}):
            self.assertEqual(read_version(), 'dev')

    def test_container_workflow_builds_multi_arch_without_pushing_pull_requests(self):
        container = (REPO_ROOT / '.github' / 'workflows' / 'container.yml').read_text()
        self.assertIn("push: ${{ github.event_name == 'push' }}", container)
        self.assertIn('linux/amd64,linux/arm64', container)
        self.assertIn('provenance: mode=max', container)
        self.assertIn('sbom: true', container)
        self.assertIn('cancel-in-progress: true', container)
        self.assertNotIn('pull_request_target', container)


class DocumentationLinkTests(unittest.TestCase):
    """Every relative link and anchor in the Markdown documents must resolve."""

    @staticmethod
    def anchors(path):
        import importlib.util
        spec = importlib.util.spec_from_file_location('update_toc', REPO_ROOT / 'scripts' / 'update_toc.py')
        toc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(toc)
        found, fenced = set(), False
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.lstrip().startswith('```'):
                fenced = not fenced
            match = None if fenced else re.match(r'^#{1,6}\s+(.*?)\s*#*\s*$', line)
            if match:
                found.add(toc.slug(re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', match.group(1))))
        return found

    def test_relative_links_and_anchors_resolve(self):
        documents = [REPO_ROOT / name for name in ('README.md', 'AGENTS.md', 'THIRD_PARTY_NOTICES.md', 'NOTICE')]
        documents += sorted((REPO_ROOT / 'docs').rglob('*.md')) + sorted((REPO_ROOT / 'tests').glob('*.md'))
        problems = []
        for document in documents:
            fenced = False
            for number, line in enumerate(document.read_text(encoding='utf-8').splitlines(), 1):
                if line.lstrip().startswith('```'):
                    fenced = not fenced
                if fenced:
                    continue
                for target in re.findall(r'(?<!\!)\[[^\]]*\]\(([^)\s]+)\)', line):
                    if re.match(r'^(https?:|mailto:)', target):
                        continue
                    name, _, anchor = target.partition('#')
                    path = (document.parent / name).resolve() if name else document
                    where = f'{document.relative_to(REPO_ROOT)}:{number} -> {target}'
                    if not path.exists():
                        problems.append(where + ' (missing file)')
                    elif anchor and path.suffix == '.md' and anchor not in self.anchors(path):
                        problems.append(where + ' (missing heading)')
        self.assertEqual(problems, [])

    def test_every_install_guide_is_linked_from_the_readme(self):
        readme = (REPO_ROOT / 'README.md').read_text()
        for guide in sorted((REPO_ROOT / 'docs' / 'install').glob('*.md')):
            self.assertIn(f'docs/install/{guide.name}', readme)
        self.assertIn('docs/troubleshooting.md', readme)


if __name__ == '__main__':
    unittest.main()
