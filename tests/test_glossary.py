import re
import shutil
import subprocess
import unittest
from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "web"
TERMS = set("""decode slot snr limit dial offset cq qso report rr73 grid dxcc band
               muf sfi kp grey voacap psk hunt calling monitor tx cat rigctld ptt alc""".split())


class GlossaryTests(unittest.TestCase):
    def test_definitions_and_section_links(self):
        page = (WEB / "help.html").read_text(encoding="utf-8")
        ids = re.findall(r'id="([^"]+)"', page)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(set(re.findall(r'href="#([^"]+)"', page)) <= set(ids))
        definitions = re.findall(r'<dt id="(\w+)">[^<]+</dt>\s*<dd>[^<]+</dd>', page)
        self.assertTrue(TERMS <= set(definitions))

    @unittest.skipUnless(shutil.which("node"), "JavaScript checks require Node")
    def test_inline_links(self):
        index = (WEB / "index.html").read_text(encoding="utf-8")
        for script in ("signals.js", "forecast.js"):
            self.assertLess(index.index("help.js"), index.index(script))
        js = (WEB / "help.js").read_text(encoding="utf-8")
        for key in "decode qso snr limit kp sfi muf grey psk voacap band".split():
            js += f'\nconsole.log(termHelp("{key}"));'
        links = subprocess.check_output(["node", "-e", js], text=True)
        for link in links.splitlines():
            self.assertNotIn("undefined", link)
            self.assertRegex(link, 'title="[^"]+"')
            self.assertIn(re.search(r'href="help.html#(\w+)"', link)[1], TERMS)
