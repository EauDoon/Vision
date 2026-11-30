"""Recipient evidence, retention boundaries and offline HTML/text rendering."""
import copy
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest

from handoff_packet import build, inspect_packet
from handoff_review import make_review, render_html, render_text
from store import DEMO_ADDRESS, TOKEN, Store
from watch_cases import Casework
from watch_collection import Collection, FIXTURE_END, FIXTURE_START


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.tags = []
        self.text = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)


class HandoffReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        store = Store(Path(directory.name) / "incident.sqlite")
        collection = Collection(store)
        work = Casework(store, collection)
        collection.after_window = work.evaluate_in
        wid = collection.create_watch("Intake watch", "synthetic", DEMO_ADDRESS, FIXTURE_START, FIXTURE_END)["id"]
        one = work.create_rule(wid,"First token rule","in",TOKEN,"45000000")["id"]
        two = work.create_rule(wid,"Second token rule","in",TOKEN,"40000000")["id"]
        three = work.create_rule(wid,"Native receipt","in","native","1")["id"]
        collection.run(wid)
        by_rule = {a["rule_id"]:a["id"] for a in work.inbox(wid)}
        cls.target, cls.other, cls.third = (by_rule[r] for r in (one,two,three))
        cid = work.open_case(cls.target, "Incident intake")["id"]
        work.attach(cid, cls.other)
        work.attach(cid, cls.third)
        work.note(cid, "Recorded receipt context <script>alert(1)</script>.")
        work.triage(cls.target, "reviewed")
        work.set_rule(one, False)
        work.set_case(cid, "closed")
        cls.packet = work.export(cid)
        cls.raw = (json.dumps(cls.packet, indent=2).replace("\n", "\r\n") + "\r\n").encode()

    def review(self, questions=None, **changes):
        if questions is None:
            questions = [(self.target, "Which receipt supports this amount?")]
        brief = dict(title="Second desk review", prepared_by="Analyst group", purpose="Check recorded observations.",
                     questions=[dict(alert_id=aid,question=q) for aid,q in questions])
        brief.update(changes)
        envelope = build(self.raw, brief)
        packet, checked, exact = inspect_packet(envelope)
        self.assertEqual(exact,self.raw)
        source = {**envelope["source"], "handoff_sha256":envelope["sha256"]}
        return make_review(packet, checked, source)

    def test_reviewer_intake_preserves_linked_facts_and_denominators(self):
        m = self.review()
        self.assertEqual(json.loads(json.dumps(m)), m)
        self.assertEqual(m["schema"], "vision/incident-review@1")
        self.assertEqual(m["counts"],dict(attached_alerts=3,attached_unique_events=2,focused_alerts=1,questions=1))
        self.assertEqual(m["case"]["status"], "closed")
        self.assertEqual(m["watch"]["address"], DEMO_ADDRESS)
        self.assertEqual(m["coverage"]["event_count"], 3)
        self.assertEqual(m["coverage"]["empty_ranges"], [[FIXTURE_START,FIXTURE_START]])
        self.assertEqual(m["coverage"]["unobserved_ranges"], [[FIXTURE_START+4,FIXTURE_END]])
        self.assertEqual(m["source"]["raw_sha256"], hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(m["source"]["packet_sha256"], self.packet["sha256"])
        self.assertEqual(m["source"]["byte_length"], len(self.raw))
        self.assertEqual(set(m["source"]), {"raw_sha256","packet_sha256","handoff_sha256","byte_length"})
        a = m["alerts"][0]
        self.assertEqual((a["id"],a["direction"],a["asset"],a["raw_amount"]), (self.target,"in",TOKEN,"48000000"))
        self.assertEqual(a["rule"]["min_raw"], "45000000")
        self.assertFalse(a["rule"]["enabled"])
        self.assertEqual([t["status"] for t in a["triage"]],["new","reviewed"])
        anchor=m["questions"][0]["anchor"]
        self.assertEqual((anchor["event_id"],anchor["rule_id"],anchor["block_number"],anchor["evidence_sha256"]),
                         (a["event_id"],a["rule"]["id"],a["block_number"],a["evidence_sha256"]))
        self.assertEqual(a["witness"]["block_number"],FIXTURE_START+3)

    def test_many_questions_share_one_evidence_section_and_triage_history(self):
        qs=[(self.target,f"What supports reading {i}?") for i in range(1,12)]
        qs.append((self.third,"Which native observation is linked?"))
        m=self.review(qs)
        self.assertEqual(m["counts"]["questions"],12)
        self.assertEqual(m["focused_alert_ids"],[self.target,self.third])
        self.assertEqual(m["alerts"][0]["question_numbers"],list(range(1,12)))
        self.assertFalse(m["alerts"][-1]["focused"])
        self.assertEqual(len(m["alerts"]),3)
        self.assertNotIn("triage",m["questions"][0])
        doc=Document(render_html(m))
        tags=doc.tags
        self.assertEqual(sum(tag=="article" and attrs["id"]==f"alert-{self.target}" for tag,attrs in tags),1)
        self.assertEqual(sum(tag=="a" and attrs["href"]==f"#alert-{self.target}" for tag,attrs in tags),11)
        self.assertEqual(render_text(m).count("Triage history"),3)

    def test_text_and_html_cover_the_evidence_timeline_source_and_empty_ranges(self):
        m=self.review()
        a=m["alerts"][0]
        for output in [render_text(m), " ".join(Document(render_html(m)).text)]:
            for value in ("Which receipt supports this amount?", "Other attached alerts", "Case history",
                          "Prepared by (self-asserted)", "unsigned", "Observed empty ranges", "Unobserved ranges",
                          f"{FIXTURE_START+4}–{FIXTURE_END}", "Recorded receipt context", "Closed", "reviewed",
                          a["event_id"], a["event"]["tx_hash"], a["witness"]["parent_hash"], a["raw_amount"],
                          a["asset"], a["rule"]["min_raw"], a["evidence_sha256"],
                          m["source"]["raw_sha256"], m["source"]["packet_sha256"], m["source"]["handoff_sha256"]):
                self.assertIn(value,output)
        self.assertEqual(render_html(m), render_html(copy.deepcopy(m)))

    def test_offline_html_has_only_internal_navigation_and_escapes_untrusted_content(self):
        attack='</title><img src=x onerror="alert(1)">& "raw"'
        m=self.review([(self.target,attack)], title=attack, prepared_by=attack, purpose=attack)
        html=render_html(m)
        doc=Document(html)
        self.assertIn(attack, " ".join(doc.text))
        self.assertNotIn("<img",html)
        self.assertNotIn("<script",html)
        self.assertEqual([tag for tag,_ in doc.tags if tag=="h1"],["h1"])
        self.assertIn("@media print",html)
        self.assertIn("@media(max-width",html)
        self.assertTrue(any(attrs.get("name")=="viewport" for _,attrs in doc.tags))
        self.assertTrue(any("default-src 'none'" in attrs.get("content","") for _,attrs in doc.tags))
        ids=[attrs["id"] for _,attrs in doc.tags if "id" in attrs]
        self.assertEqual(len(ids),len(set(ids)))
        for tag,attrs in doc.tags:
            self.assertNotIn(tag,("script","iframe","object","img","link","form"))
            self.assertFalse(any(key.startswith("on") or key=="src" for key in attrs))
            if "href" in attrs:
                self.assertTrue(attrs["href"].startswith("#"))
                self.assertIn(attrs["href"][1:],ids)

    def test_untrusted_breaks_and_directional_controls_stay_visible_inside_fields(self):
        text = "First line\nFake heading\u202ezz\u2028last"
        m=self.review(purpose=text)
        for output in (render_text(m),render_html(m)):
            self.assertNotIn("\u202e",output)
            self.assertNotIn("\u2028",output)
            self.assertNotIn("\nFake heading",output)
            self.assertIn(r"First line\u000aFake heading\u202ezz\u2028last",output)

    def test_view_rejects_mismatched_source_info_and_question_anchors(self):
        base=self.review()
        q=copy.deepcopy(base["questions"][0])
        q.pop("number")
        brief={**base["brief"], "questions":[q]}
        source=base["source"]
        for key,value in (("packet_sha256","0"*64),("raw_sha256","digest"),("byte_length",True)):
            with self.assertRaises(ValueError):
                make_review(self.packet, brief, {**source,key:value})
        q["anchor"]["evidence_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"anchor"):
            make_review(self.packet,brief,source)

    def test_all_attachments_focused_explicitly_marks_empty_other_group(self):
        m=self.review([(aid,"Check this receipt.") for aid in (self.target,self.other,self.third)])
        self.assertIn("Other attached alerts (0)\nNone",render_text(m))
        self.assertIn("<h2>Other attached alerts (0)</h2><p>None</p>",render_html(m))
