import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import caption_image  # noqa: E402


class CaptionsJson(unittest.TestCase):
    def test_three_languages_six_captions(self):
        d = caption_image.load()
        ids = [p["id"] for p in d["panels"]]
        self.assertEqual(len(ids), 6)
        for lang in ("zh", "en", "de"):
            self.assertEqual(sorted(d[lang]["captions"]), sorted(ids), lang)
            self.assertEqual(sorted(d[lang]["title"]), sorted(ids), lang)
            self.assertTrue(d[lang]["banner_alt"] and d[lang]["before_after_alt"])
        for p in d["panels"]:
            for doc in p["docs"]:
                self.assertTrue(os.path.exists(os.path.join(ROOT, doc.split("#")[0])), doc)

    def test_readmes_in_step(self):
        self.assertEqual(caption_image.readme_status(caption_image.load(), write=False), [])


try:
    import PIL  # noqa: F401
except ImportError:  # Pillow is only a dependency of this tool
    PIL = None


@unittest.skipIf(PIL is None, "Pillow not installed")
class Render(unittest.TestCase):
    def test_finds_six_strips_and_renders(self):
        with tempfile.TemporaryDirectory() as t:
            src = caption_image.make_test(os.path.join(t, "blank.jpg"))
            for lang in ("en", "de", "zh"):
                if not caption_image.find_font(lang):
                    continue
                out, boxes, _ = caption_image.render(src, lang, os.path.join(t, lang + ".jpg"))
                self.assertEqual(len(boxes), 6)
                self.assertTrue(os.path.getsize(out) > 0)


if __name__ == "__main__":
    unittest.main()
