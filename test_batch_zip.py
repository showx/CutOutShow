import io
from pathlib import Path
import shutil
import subprocess
import unittest
import zipfile


@unittest.skipUnless(shutil.which("node"), "Node.js is required to exercise the browser ZIP builder")
class BatchZipTests(unittest.TestCase):
    def run_zip_script(self, script):
        page = Path(__file__).with_name("preview.html").read_text(encoding="utf-8")
        helper = page.split('<script id="batchZipTools">', 1)[1].split("</script>", 1)[0]
        result = subprocess.run(
            ["node", "--input-type=module"], input=(helper + "\n" + script).encode("utf-8"),
            capture_output=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        return result.stdout

    def test_unicode_and_conflicting_names_extract_without_losing_entries(self):
        result = self.run_zip_script(r"""
            const names = ['../系列/商品.png', '商品 (2).png', '商品.png', 'A.png', 'a.png', 'dir\\NUL.png',
                           'file:name.png', '人'.repeat(150) + '.png']
            const zip = await buildBatchZip(names.map((name, i) => ({ name, blob: new Blob([String(i)]) })))
            process.stdout.write(Buffer.from(await zip.arrayBuffer()))
        """)
        with zipfile.ZipFile(io.BytesIO(result)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(archive.namelist(), [
                "商品.png", "商品 (2).png", "商品 (3).png", "A.png", "a (2).png", "_NUL.png",
                "file_name.png", "人" * 83 + ".png",
            ])
            for index, info in enumerate(archive.infolist()):
                self.assertTrue(info.flag_bits & 0x0800)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(archive.read(info), str(index).encode())

    def test_zip32_limits_fail_before_copying_any_blob(self):
        self.run_zip_script("""
            import assert from 'node:assert/strict'
            await assert.rejects(() => buildBatchZip(Array(65535)), /数量/)
            const almostFull = { size: 0xffffffff - 120 }
            const small = { size: 10 }
            await assert.rejects(() => buildBatchZip([{ name: '1.png', blob: almostFull },
                                                       { name: '2.png', blob: small }]), /大小/)
        """)
