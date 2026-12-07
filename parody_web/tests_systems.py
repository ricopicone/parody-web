"""The systems pages (/systems/<version>/) and the home page's systems block.

A system page shows what the system is, the specific system the book's labs
use (T1a, D1a) with its setup link, one parts list, and details only for the
parts that have more to say. The fixture mirrors the shape parody writes."""
import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings

from .systems import present_system


def _choice(name, h, kind="specific", configs=(), description="", fields=(),
            suppliers=()):
    return {"kind": kind, "name": name, "hash": h, "description": description,
            "fields": [list(f) for f in fields],
            "suppliers": [{"name": n, "url": u} for n, u in suppliers],
            "configurations": list(configs)}


def _component(subsystem, title, name="", description="", quantity="",
               specs=(), suppliers=(), choices=(), configs=(), h=""):
    return {"subsystem": subsystem, "subsystem_title": title, "name": name,
            "kind": "", "description": description, "hash": h or subsystem[:2],
            "quantity": quantity, "specs": [list(s) for s in specs],
            "suppliers": [{"name": n, "url": u} for n, u in suppliers],
            "choices": list(choices), "configurations": list(configs)}


T1 = {
    "track": "ts", "version": "T1", "title": "T1 target system",
    "description": "myRIO system with a current amplifier",
    "configurations": [{"version": "T1a",
                        "description": "A T1 system with a Grayhill keypad.",
                        "setup": "/t1a-setup", "release": ""}],
    "components": [
        _component("target-computer", "target computer",
                   name="NI myRIO 1900", description="A single-board computer.",
                   quantity="1", specs=[("FPGA", "Artix-7")],
                   suppliers=[("NI", "https://ni.com/myrio")], configs=["T1a"]),
        _component("ui-keypad", "user interface subsystem", name="Keypad",
                   description="A 16-key keypad.", quantity="1",
                   specs=[("Keys", "16")],
                   choices=[_choice(
                       "Grayhill 88BB2", "g8", configs=["T1a"],
                       fields=[("Setup", "[labeling the keypad](/grayhill-88bb2-setup)"),
                               ("Legend sheet", "Grayhill 87AC2046")],
                       suppliers=[("Digi-Key", "https://digikey.com/g8"),
                                  ("Mouser", "https://mouser.com/g8")])]),
        _component("electromechanical-subsystem-amplifier",
                   "electromechanical subsystem", name="Current amplifier",
                   quantity="1",
                   choices=[
                       _choice("Maxon ESCON 24/2", "es", configs=["T1a"],
                               fields=[("Max current, for less than 4 s (A)",
                                        "6, a long value that has to wrap inside its cell")]),
                       _choice("Junus JSP-090-20", "ju",
                               description="An older amplifier.")]),
        _component("electromechanical-subsystem-bearings",
                   "electromechanical subsystem", name="External bearings",
                   description="Bearings that support the shaft.", quantity="1"),
        _component("prototyping-nand", "prototyping and testing hardware",
                   name="NAND IC", quantity="1",
                   choices=[_choice("TI SN7438N", "sn", kind="unspecific",
                                    configs=["T1a"],
                                    suppliers=[("Digi-Key", "https://digikey.com/sn")])]),
        _component("prototyping-jumper", "prototyping and testing hardware",
                   name="Jumper wire", quantity="20",
                   choices=[_choice("Twin TW-MM-10C", "tw", kind="unspecific",
                                    suppliers=[("Mouser", "https://mouser.com/tw")])]),
    ],
}

D1 = {
    "track": "ds", "version": "D1", "title": "D1 development system",
    "description": "VS Code with a development container",
    "configurations": [{"version": "D1a",
                        "description": "A D1 system with the D1a image.",
                        "setup": "/d1a-setup", "release": "D1a.2"}],
    "components": [
        _component("dev-computer", "Development computer",
                   description="A computer with Windows, macOS, or Linux.",
                   choices=[_choice("64-bit x86", "x8"), _choice("64-bit ARM", "ar")]),
        _component("container-engine", "Container engine",
                   description="Runs the development container.",
                   choices=[
                       _choice("Docker Desktop (Windows and macOS)", "dd",
                               suppliers=[("Docker", "https://docker.com/desktop")]),
                       _choice("Docker Engine (Linux)", "de",
                               suppliers=[("Docker", "https://docs.docker.com/engine")])]),
        _component("ide", "Integrated development environment (IDE)",
                   name="Visual Studio Code (VS Code)",
                   description="Opens the workspace in the container.",
                   suppliers=[("Microsoft", "https://code.visualstudio.com/")]),
        _component("ide-extensions", "VS Code extensions",
                   choices=[_choice("Dev Containers and C/C++", "dc", configs=["D1a"],
                                    suppliers=[("Dev Containers", "https://m.v/dc"),
                                               ("C/C++", "https://m.v/cpp")])]),
    ],
}

ARTIFACT = {
    "schema_version": 2, "slug": "sbook", "title": "S Book",
    "author": ["A. Author"], "parts": [T1, D1],
    "chapters": [{"title": "Ch", "slug": "ch", "hash": "c1", "sections": [
        {"title": "Overview", "slug": "overview", "hash": "o1",
         "html": "<p>body</p>"}]}],
}


def _items(view):
    return {i["id"]: i for g in view["groups"] for i in g["items"]}


class PresentSystemTests(SimpleTestCase):
    def test_the_specific_system_names_the_model_column(self):
        self.assertEqual(present_system(T1)["column"], "T1a")

    def test_a_component_that_is_itself_a_part_is_titled_by_its_subsystem(self):
        tc = _items(present_system(T1))["target-computer"]
        self.assertEqual(tc["role"], "Target computer")
        self.assertEqual([p["name"] for p in tc["parts"]], ["NI myRIO 1900"])
        self.assertEqual(tc["parts"][0]["fields"], [["FPGA", "Artix-7"]])
        self.assertEqual(tc["requirements"], [])

    def test_the_part_the_specific_system_uses_is_listed_and_the_rest_are_alternatives(self):
        amp = _items(present_system(T1))["electromechanical-subsystem-amplifier"]
        self.assertEqual([p["name"] for p in amp["parts"]], ["Maxon ESCON 24/2"])
        self.assertEqual([p["name"] for p in amp["alternatives"]], ["Junus JSP-090-20"])
        self.assertEqual(amp["parts"][0]["used_by"], ["T1a"])

    def test_setup_fields_are_set_apart_from_the_specifications(self):
        kp = _items(present_system(T1))["ui-keypad"]
        part = kp["parts"][0]
        self.assertEqual(part["setup"], ["[labeling the keypad](/grayhill-88bb2-setup)"])
        self.assertEqual(part["fields"], [["Legend sheet", "Grayhill 87AC2046"]])
        self.assertEqual(kp["requirements"], [["Keys", "16"]])

    def test_without_a_specific_system_every_choice_is_an_option(self):
        engine = _items(present_system(D1))["container-engine"]
        self.assertEqual(engine["mode"], "options")
        self.assertEqual(len(engine["parts"]), 2)
        self.assertEqual(engine["alternatives"], [])

    def test_an_unspecific_part_is_an_example(self):
        nand = _items(present_system(T1))["prototyping-nand"]
        self.assertTrue(nand["parts"][0]["example"])

    def test_a_component_with_no_part_has_none(self):
        b = _items(present_system(T1))["electromechanical-subsystem-bearings"]
        self.assertEqual(b["parts"], [])
        self.assertEqual(b["role"], "External bearings")

    def test_only_parts_with_more_to_say_get_details(self):
        items = _items(present_system(T1))
        self.assertTrue(items["ui-keypad"]["has_detail"])
        self.assertFalse(items["prototyping-jumper"]["has_detail"])
        self.assertFalse(_items(present_system(D1))["ide-extensions"]["has_detail"])

    def test_a_part_whose_only_detail_is_a_description_keeps_it_in_the_list(self):
        d1 = _items(present_system(D1))
        engine = d1["container-engine"]
        self.assertFalse(engine["has_detail"])
        self.assertEqual(engine["note"], "Runs the development container.")
        # a component that is itself a part, with only a description
        self.assertEqual(d1["ide"]["note"], "Opens the workspace in the container.")
        self.assertFalse(d1["ide"]["has_detail"])
        bearings = _items(present_system(T1))["electromechanical-subsystem-bearings"]
        self.assertEqual(bearings["note"], "Bearings that support the shaft.")
        keypad = _items(present_system(T1))["ui-keypad"]
        self.assertEqual(keypad["note"], "")

    def test_a_note_beside_several_parts_starts_in_the_second_row(self):
        # the rows of a part with several options stay tight; its note goes
        # in the cell under its name, which spans the rows after the first
        d1 = _items(present_system(D1))
        computer = d1["dev-computer"]
        self.assertEqual((computer["role_span"], computer["note_span"]), (1, 1))
        ide = d1["ide"]
        self.assertEqual((ide["role_span"], ide["note_span"]), (1, 0))
        three = json.loads(json.dumps(D1["components"][0]))
        three["choices"].append(_choice("64-bit RISC-V", "rv"))
        item = present_system({"components": [three]})["groups"][0]["items"][0]
        self.assertEqual((item["role_span"], item["note_span"]), (1, 2))
        three["description"] = ""
        item = present_system({"components": [three]})["groups"][0]["items"][0]
        self.assertEqual((item["role_span"], item["note_span"]), (3, 0))

    def test_components_are_grouped_by_subsystem(self):
        groups = present_system(T1)["groups"]
        self.assertEqual([g["title"] for g in groups],
                         ["Target computer", "User interface subsystem",
                          "Electromechanical subsystem",
                          "Prototyping and testing hardware"])
        # a group that is one component of the same name has no heading of its own
        self.assertFalse(groups[0]["show_title"])
        self.assertTrue(groups[1]["show_title"])

    def test_a_development_system_is_not_grouped(self):
        view = present_system(D1)
        self.assertFalse(view["grouped"])
        self.assertFalse(view["has_quantity"])

    def test_a_components_own_suppliers_are_kept_beside_its_choices(self):
        comp = json.loads(json.dumps(T1["components"][1]))
        comp["suppliers"] = [{"name": "Grayhill", "url": "https://grayhill.com"}]
        item = present_system({"components": [comp]})["groups"][0]["items"][0]
        self.assertEqual(item["suppliers"], comp["suppliers"])
        self.assertTrue(item["has_detail"])

    def test_old_parts_data_without_specific_systems_still_presents(self):
        old = json.loads(json.dumps(T1))
        old.pop("configurations")
        for c in old["components"]:
            c.pop("configurations")
            for ch in c["choices"]:
                ch.pop("configurations")
        view = present_system(old)
        self.assertEqual(view["column"], "Model")
        amp = _items(view)["electromechanical-subsystem-amplifier"]
        self.assertEqual(amp["mode"], "options")


@override_settings(BOOK_SLUG="sbook")
class SystemsPageTests(TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(ARTIFACT))
            call_command("import_artifact", str(p), "--slug", "sbook")
        self.t1 = Client().get("/systems/T1/")
        self.d1 = Client().get("/systems/D1/")

    def test_no_collapsible_sections(self):
        self.assertNotContains(self.t1, "<details")
        self.assertNotContains(self.d1, "<details")

    def test_no_part_is_called_recommended(self):
        self.assertNotContains(self.t1, "recommended")

    def test_the_specific_system_and_its_setup_link_lead_the_page(self):
        self.assertContains(self.t1, '<a href="/t1a-setup">Set up T1a</a>', html=True)
        self.assertContains(self.t1, "A T1 system with a Grayhill keypad.")
        self.assertContains(self.d1, '<a href="/d1a-setup">Set up D1a</a>', html=True)
        self.assertContains(self.d1, "D1a.2")

    def test_the_parts_list_names_each_part_once_with_its_suppliers(self):
        body = self.t1.content.decode()
        table = body[body.index('class="parts-list'):body.index("</table>")]
        self.assertIn("Maxon ESCON 24/2", table)
        self.assertNotIn("Junus JSP-090-20", table)
        self.assertIn('href="https://digikey.com/g8"', table)

    def test_alternatives_are_listed_apart(self):
        body = self.t1.content.decode()
        alt = body.index("Alternatives")
        self.assertLess(alt, body.index("Junus JSP-090-20", alt))

    def test_anchors_for_each_component_are_kept(self):
        for anchor in ("ui-keypad", "electromechanical-subsystem-amplifier",
                       "prototyping-jumper", "target-computer"):
            self.assertContains(self.t1, f'id="{anchor}"')
        self.assertContains(self.d1, 'id="ide-extensions"')

    def test_setup_links_and_markup_render(self):
        self.assertContains(
            self.t1, '<a href="/grayhill-88bb2-setup">labeling the keypad</a>', html=True)

    def test_an_example_part_says_an_equivalent_works(self):
        self.assertContains(self.t1, "or equivalent")

    def test_options_read_as_a_choice(self):
        self.assertContains(self.d1, "Docker Engine (Linux)")
        self.assertContains(self.d1, ">or<")

    def test_a_note_beside_several_parts_is_read_once(self):
        body = self.d1.content.decode()
        note = "A computer with Windows, macOS, or Linux."
        self.assertEqual(body.count(note), 2)
        self.assertIn('<span class="row-note row-note-split">' + note, body)
        self.assertIn('<td class="role-note" aria-hidden="true"><span class="row-note">' + note, body)

    def test_a_short_description_is_shown_in_the_parts_list(self):
        body = self.d1.content.decode()
        table = body[body.index('class="parts-list'):body.index("</table>")]
        self.assertIn("Runs the development container.", table)

    def test_the_other_system_is_linked(self):
        self.assertContains(self.t1, 'href="/systems/D1/"')


@override_settings(BOOK_SLUG="sbook")
class HomeSystemsTests(TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(ARTIFACT))
            call_command("import_artifact", str(p), "--slug", "sbook")
        self.r = Client().get("/")

    def test_each_system_is_described_with_its_parts_list_and_setup(self):
        self.assertContains(self.r, '<a href="/systems/T1/">T1 target system</a>', html=True)
        self.assertContains(self.r, "VS Code with a development container")
        self.assertContains(self.r, '<a href="/d1a-setup">Set up D1a</a>', html=True)

    def test_the_old_parts_and_suppliers_line_is_gone(self):
        self.assertNotContains(self.r, "parts &amp; suppliers")

    def test_the_systems_come_before_the_contents(self):
        body = self.r.content.decode()
        self.assertLess(body.index("/systems/T1/"), body.index("book-toc"))
