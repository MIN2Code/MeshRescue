from html.parser import HTMLParser
from pathlib import Path
import unittest


class FeedbackTest(unittest.TestCase):
    def test_feedback_link_never_includes_user_or_model_data(self):
        root=Path(__file__).resolve().parents[1]
        links=[]
        class Links(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag=="a" and dict(attrs).get("id")=="feedback":
                    links.append(dict(attrs))
        Links().feed((root/'ui/index.html').read_text(encoding='utf8'))
        self.assertEqual(len(links),1)
        link=links[0]
        self.assertEqual(link["href"],"https://github.com/MIN2Code/MeshRescue/issues/new?template=repair-failure.yml")
        self.assertIn("noreferrer",link["rel"])
        self.assertTrue((root/'.github/ISSUE_TEMPLATE/repair-failure.yml').is_file())
