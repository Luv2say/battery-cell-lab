import sys; sys.dont_write_bytecode = True
"""End-to-end checks of full-canvas readback with synthetic visual observations."""

import shutil
import subprocess
import unittest
from contextlib import ExitStack

try:
    from PIL import Image, ImageDraw
except ImportError as exc:
    raise RuntimeError("The raster contract tests need Pillow") from exc

if __package__:
    from . import test_water_labels as stages
else:
    import test_water_labels as stages


def wetland_plan():
    return {"source": "wetland.png", "product": "flux.png", "labels": [
        {"id": "gas", "before": "CO₂: flx (daily, upstream)", "after": "CO₂: flux (daily, upstream)"},
        {"id": "model", "before": "DOMs", "after": "POMs"},
    ]}


def plot(labels):
    image = Image.new("RGB", (512, 272), "white")
    pen = ImageDraw.Draw(image)
    pen.line([(25, 118), (25, 250), (490, 250)], fill="#243440", width=3)
    pen.line([(25, 170), (120, 208), (245, 123), (360, 194), (490, 155)], fill="#096d95", width=5)
    for index, label in enumerate(labels):
        y = 22 + 42 * index
        if label.startswith("CO₂"):
            pen.text((20, y), "CO", fill="black")
            pen.text((36, y + 4), "2", fill="black")
            pen.text((43, y), label[3:], fill="black")
        else:
            pen.text((20, y), label, fill="black")
    return image


def visual(key, text):
    return {"id": key, "source": "vlm", "engine": "synthetic-wetland-reader", "observed_text": text}


def observations():
    return [visual("gas", "CO₂：  flux\n（daily， upstream）"), visual("model", "POMs")]


def prepare_raster(root, plan, through=3, contract=None):
    stages.prepare(root, plan, source=None, task="Revise the wetland flux labels without changing the trace.")
    if contract is not None:
        path = root / "input/case.json"
        stages.write_json(path, dict(stages.read_json(path), output_contract=contract))
    plot(row["before"] for row in plan["labels"]).save(root / "input" / plan["source"])
    stages.first_stages(root, min(through, 2))
    if through == 3:
        plot(row["after"] for row in plan["labels"]).save(root / "app/work/candidate-1.png")
        stages.run_stage(root, 3)
    return root


def release(root, proof):
    stages.write_json(root / "app/work/labels_check.json", proof)
    stages.run_stage(root, 4)
    result = stages.run_stage(root, 5)
    return result, stages.read_json(root / "app/output/labels_check.json")


class CleanPlateAndErase(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(stages.hydrology_sandbox()).resolve()
        self.work = self.root / "app/work"

    def invoke(self, script, *args, expected=0):
        proc = stages.exercise_cli(self.root, script, "--input", str(self.root / "input"),
                                   "--work", str(self.work), "--output", str(self.root / "app/output"), *args)
        self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
        self.assertNotIn(b"Traceback", proc.stderr)

    def prepare_plate(self):
        plan = dict(wetland_plan(), labels=[
            {"id": "model", "before": "DOMs", "after": "POMs", "box": [15, 15, 210, 60], "size": 23},
            {"id": "dry", "before": "Dry season", "not_in_figure": True},
            {"id": "old", "before": "Old cutoff", "after": "", "box": [15, 60, 210, 100]}])
        stages.prepare(self.root, plan, source=None)
        plot(["DOMs", "Old cutoff"]).save(self.root / "input/wetland.png")
        stages.write_json(self.root / "input/font_rules.json", {"min_size": 16, "max_size": 20,
                                                               "color": "#16355f", "align": "left"})
        stages.first_stages(self.root, 2)
        plate = plot([])
        plate.save(self.work / "clean-1.png")
        return plate

    def test_clean_plate_typesets_visible_labels_and_preserves_hydrograph(self):
        plate = self.prepare_plate()
        locked = stages.state(self.root, 2)["payload"]["editions"][0]
        self.assertEqual([r["id"] for r in locked["labels"]], ["model", "old"])
        self.assertEqual([r["id"] for r in locked["not_in_figure"]], ["dry"])
        self.assertNotIn("Dry season", (self.work / "edit-prompt-1.md").read_text(encoding="utf-8"))
        before = stages.digest(self.work / "clean-1.png")
        self.invoke("patch_pixels", "--clean", "clean-1.png")
        first = stages.digest(self.work / "candidate-1.png")
        self.invoke("place_type", "--clean")
        self.assertEqual(stages.digest(self.work / "candidate-1.png"), first)
        self.assertEqual(stages.digest(self.work / "clean-1.png"), before)
        draft = stages.state(self.root, 3)["payload"]["drafts"][0]
        font_rows = draft["audit"]["clean_plate"]["typeset"]
        self.assertEqual([(r["id"], r["size_px"], r["align"]) for r in font_rows], [("model", 20, "left")])
        with Image.open(self.work / draft["preview"]) as image:
            proof = image.convert("RGB")
        self.assertEqual(font_rows[0]["color"], "#16355f")
        # Thin faces can antialias every pixel. Check that the darkest ink is the
        # requested RGB blended over white at a single opacity across channels.
        tile = proof.crop((15, 15, 210, 60))
        darkest = min(rgb for _, rgb in tile.getcolors(tile.width * tile.height))
        opacity = (255 - darkest[0]) / (255 - 22)
        self.assertTrue(0.5 < opacity <= 1)
        for channel, ink in zip(darkest, (22, 53, 95)):
            self.assertAlmostEqual(channel, 255 - opacity * (255 - ink), delta=1)
        bounds = (0, 60, 512, 272)
        self.assertEqual(proof.crop(bounds).tobytes(), plate.crop(bounds).tobytes())
        stages.run_stage(self.root, 4)
        result = stages.run_stage(self.root, 5)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["visual_verified"])
        self.assertIn(result["readback_status"], ("text_only", "tesseract"))
        self.assertEqual(result["total_labels"], 2)
        self.assertTrue((self.root / "app/output/flux.png").is_file())
        stages.provide(self.root, [visual("model", "POMs"),
                                   dict(visual("old", ""), erased=True)])
        stages.run_stage(self.root, 4)
        reviewed = stages.run_stage(self.root, 5)
        self.assertTrue(reviewed["visual_verified"])
        self.assertEqual(reviewed["status"], "completed")

    def test_clean_helper_relocks_a_new_plan_before_typesetting(self):
        self.prepare_plate()
        plan = stages.read_json(self.root / "input/case.json")["lettering"]
        plan["labels"][0]["after"] = "DIC"
        stages.write_json(self.work / "lettering.json", plan)
        self.invoke("patch_pixels", "--clean")
        updated = stages.state(self.root, 2)
        self.assertTrue(updated["passed"])
        self.assertEqual(updated["payload"]["editions"][0]["labels"][0]["after"], "DIC")
        self.assertEqual(updated["plan_sha256"], stages.digest(self.work / "lettering.json"))
        self.assertTrue((self.work / "candidate-1.png").is_file())

    def test_unavailable_mandatory_font_never_produces_a_fake_candidate(self):
        self.prepare_plate()
        self.invoke("patch_pixels", "--clean", "--font", "EstuaryMissingFont7941", expected=2)
        self.assertFalse((self.work / "candidate-1.png").exists())

    def test_strict_channel_threshold_and_smooth_erasure_without_touching_neighbor(self):
        sys.path.insert(0, str(stages.SCRIPTS))
        self.addCleanup(sys.path.remove, str(stages.SCRIPTS))
        from patch_pixels import feather_changes
        source = Image.new("RGBA", (140, 70), "white")
        source.paste("black", (15, 20, 40, 44))
        edited = source.copy()
        edited.paste("white", (15, 20, 40, 44))
        edited.paste((205, 205, 205, 255), (15, 20, 16, 44))
        edited.putpixel((70, 30), (255, 242, 255, 255))
        edited.putpixel((100, 30), (255, 243, 255, 255))
        labels = [{"after": "", "box": [13, 18, 42, 46]}, {"after": "Q", "box": [60, 20, 85, 50]}]
        proof, info = feather_changes(source, edited, "long_title_and_delete", labels)
        self.assertEqual((info["threshold"], info["radius"]), (12, 3))
        self.assertIn(info["expansion"], (10, 11, 12))
        self.assertEqual(info["changed_pixels"], 25 * 24 + 1)
        self.assertGreater(info["erasure_edge_pixels"], 0)
        self.assertGreater(proof.getpixel((15, 30))[0], 205)
        self.assertEqual(proof.getpixel((70, 30)), edited.getpixel((70, 30)))
        self.assertEqual(proof.getpixel((100, 30)), source.getpixel((100, 30)))


class FullCanvasContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cleanup = ExitStack()
        cls.addClassCleanup(cleanup.close)
        cls.pool = cleanup.enter_context(stages.hydrology_sandbox())
        cls.base = prepare_raster(cls.pool / "baseline", wetland_plan())

    def branch(self):
        return shutil.copytree(self.base, self.pool / self._testMethodName)

    def test_sparse_gauge_edits_feather_separately_and_publish_only_the_proof(self):
        plan = dict(wetland_plan(), composite=True, labels=[{"id": key, "before": "I", "after": "T"}
                                                            for key in ("north", "south")])
        root = stages.prepare(self.pool / "sparse", plan, source=None)
        source = root / "input/wetland.png"
        candidate = root / "app/work/candidate-1.png"
        original = plot([])
        pen = ImageDraw.Draw(original)
        for x, name in ((100, "North gauge"), (400, "South gauge")):
            pen.text((x - 30, 15), name, fill="black")
            pen.rectangle((x - 1, 50, x + 1, 76), fill="black")
        original.save(source)
        stages.first_stages(root, 2)
        # Two added crossbars change I into T. A small encoding shift affects every white pixel.
        edited = original.point(lambda v: max(0, v - 9))
        pen = ImageDraw.Draw(edited)
        for x in (100, 400):
            pen.rectangle((x - 10, 50, x + 10, 52), fill="black")
        edited.putpixel((250, 51), (243, 255, 255))  # A channel difference of 12 is outside the >12 mask.
        edited.save(candidate)
        inputs = [stages.digest(path) for path in (source, candidate)]
        stages.run_stage(root, 3)
        draft = stages.state(root, 3)["payload"]["drafts"][0]
        composite = draft["audit"]["composite"]
        self.assertTrue(composite["applied"])
        self.assertAlmostEqual(composite["changed_fraction"], 2 * 18 * 3 / (512 * 272))
        with Image.open(root / "app/work" / draft["preview"]) as image:
            proof = image.convert("RGB")
        for x in (100, 400):
            self.assertEqual(proof.getpixel((x + 8, 51)), (0, 0, 0))
            ramp = [proof.getpixel((x + i, 51))[0] for i in range(11, 34)]
            self.assertEqual(ramp, [255] * len(ramp))
            self.assertIn([9, 9, 9], composite["tone_offsets_rgb"])
        for box in ((145, 0, 355, 272), (0, 100, 512, 272)):
            self.assertEqual(proof.crop(box).tobytes(), original.crop(box).tobytes())
        result, receipt = release(root, [visual(key, "T") for key in ("north", "south")])
        self.assertTrue(result["all_verified"])
        self.assertEqual(receipt["pixel_audit"]["composite"], composite)
        with Image.open(root / "app/output/flux.png") as published:
            self.assertEqual(published.convert("RGB").tobytes(), proof.tobytes())
        self.assertEqual(inputs, [stages.digest(path) for path in (source, candidate)])

    def test_glossary_translation_preserves_the_whole_candidate_despite_small_edits(self):
        plan = dict(wetland_plan(), scenario="glossary_translate")
        root = prepare_raster(self.pool / "translate", plan, through=2)
        edited = plot(row["after"] for row in plan["labels"]).point(lambda v: max(0, v - 5))
        edited.save(root / "app/work/candidate-1.png")
        stages.run_stage(root, 3)
        draft = stages.state(root, 3)["payload"]["drafts"][0]
        self.assertFalse(draft["audit"]["composite"]["applied"])
        with Image.open(root / "app/work" / draft["preview"]) as proof:
            self.assertEqual(proof.convert("RGB").tobytes(), edited.tobytes())

    def test_single_channel_mask_includes_exactly_45_percent_but_skips_larger_regions(self):
        for width in (180, 181):
            with self.subTest(width=width):
                root = stages.prepare(self.pool / f"coverage-{width}", dict(wetland_plan(), composite=True), source=None)
                original = Image.new("RGB", (400, 200), "white")
                original.save(root / "input/wetland.png")
                stages.first_stages(root, 2)
                edited = Image.new("RGB", original.size, (251, 255, 255))
                edited.paste((236, 255, 255), (0, 0, width, 200))
                edited.save(root / "app/work/candidate-1.png")
                stages.run_stage(root, 3)
                draft = stages.state(root, 3)["payload"]["drafts"][0]
                composite = draft["audit"]["composite"]
                self.assertEqual(composite["applied"], width == 180)
                self.assertAlmostEqual(composite["changed_fraction"], width / 400)
                with Image.open(root / "app/work" / draft["preview"]) as image:
                    proof = image.convert("RGB")
                self.assertEqual(proof.getpixel((60, 100)), (240 if width == 180 else 236, 255, 255))
                if width == 180:
                    self.assertEqual(proof.getpixel((350, 100)), (255, 255, 255))
                else:
                    self.assertEqual(proof.tobytes(), edited.tobytes())

    def test_unboxed_png_audits_the_frame_and_binds_the_overview(self):
        root = self.branch()
        work = root / "app/work"
        draft = stages.state(root, 3)["payload"]["drafts"][0]
        self.assertEqual(draft["audit"]["protected_pixels"], 512 * 272)
        self.assertGreaterEqual(draft["audit"]["grid_corr"], 0.65)
        self.assertEqual(len(draft["zooms"]), 2)
        for view in draft["zooms"]:
            self.assertIsNone(view["pixel_box"])
            self.assertEqual((view["scale"], view["file"], view["sha256"]),
                             (1, draft["preview"], draft["preview_sha256"]))
        self.assertFalse(list(work.glob("zoom-*.png")))
        tiles = [name for name in draft["views"] if name.startswith("tile-")]
        self.assertEqual(len(tiles), 4)
        for tile in tiles:
            self.assertEqual(stages.digest(work / tile), draft["views"][tile])
        result, audit = release(root, {"labels": observations()})
        self.assertTrue(result["all_verified"])
        self.assertEqual(audit["verified_count"], 2)
        self.assertEqual(audit["checks"][0]["observed_text"], observations()[0]["observed_text"])
        for row in audit["checks"]:
            self.assertEqual(row["product"], "flux.png")
            self.assertIsNone(row["box"])
            self.assertEqual(row["preview_sha256"], draft["preview_sha256"])
            self.assertEqual(row["zoom_sha256"], draft["preview_sha256"])
            self.assertEqual(row["inferred_hashes"], ["preview_sha256", "zoom_sha256"])

    def test_unboxed_jpeg_and_jpg_publish_real_jpeg_with_two_disclosed_misreads(self):
        for suffix in ("jpg", "jpeg"):
            with self.subTest(source=suffix):
                product_name = "wetland." + suffix
                plan = dict(wetland_plan(), source="inlet." + suffix, product=product_name)
                root = prepare_raster(self.pool / suffix, plan, contract={"figure": {"value": product_name}})
                rows = [visual("gas", "CO2: flux (daily, upstream)"), visual("model", "POMS")]
                result, audit = release(root, rows)
                self.assertEqual(result["status"], "needs_review")
                self.assertTrue(result["uncertainty"])
                self.assertEqual((audit["verified_count"], audit["total_labels"]), (0, 2))
                self.assertFalse(audit["all_verified"])
                self.assertEqual([item["verified"] for item in audit["labels"]], [False, False])
                self.assertEqual(audit["checks"], audit["labels"])
                self.assertEqual({w["id"] for w in result["warnings"]
                                  if w.get("code") == "LABEL_READBACK_MISMATCH"}, {"gas", "model"})
                with Image.open(root / "app/output" / product_name) as product:
                    self.assertEqual(product.format, "JPEG")
                    with Image.open(root / "app/work/proof-1.png") as proof:
                        self.assertEqual(proof.format, "PNG")
                        self.assertEqual(proof.convert("RGB").tobytes(), product.convert("RGB").tobytes())

    def test_boxed_and_unboxed_vlm_observations_use_the_correct_proofs(self):
        plan = wetland_plan()
        plan["labels"][0]["box"] = [10, 10, 380, 54]
        root = prepare_raster(self.pool / "mixed", plan)
        draft = stages.state(root, 3)["payload"]["drafts"][0]
        zoom, overview = draft["zooms"]
        self.assertEqual((zoom["scale"], overview["scale"]), (3, 1))
        self.assertNotEqual(zoom["sha256"], overview["sha256"])
        rows = observations()
        rows[0]["preview_sha256"] = draft["preview_sha256"]
        rows[1]["zoom_sha256"] = overview["sha256"]
        result, audit = release(root, {"checks": rows[::-1]})
        self.assertTrue(result["all_verified"])
        self.assertEqual([row["zoom_sha256"] for row in audit["labels"]],
                         [zoom["sha256"], overview["sha256"]])
        self.assertEqual([row["inferred_hashes"] for row in audit["labels"]],
                         [["zoom_sha256"], ["preview_sha256"]])

    def test_multiple_mismatches_cannot_satisfy_explicit_verification_requirement(self):
        root = prepare_raster(self.pool / "strict", wetland_plan(), contract={"all_verified": {"const": True}})
        stages.provide(root, [visual("gas", "CO2"), visual("model", "POMS")])
        stages.run_stage(root, 4)
        result = stages.run_stage(root, 5, False)
        self.assertIn("all_verified", result["needs_agent_mapping"])
        self.assertEqual(result["verified_count"], 0)

    def test_explicit_vlm_hashes_and_product_are_never_silently_replaced(self):
        root = self.branch()
        for field, invalid in (("preview_sha256", "0" * 64), ("zoom_sha256", "a" * 64),
                               ("preview_sha256", None), ("zoom_sha256", ""), ("product", "pond.png")):
            with self.subTest(field=field, invalid=invalid):
                rows = observations()
                rows[0][field] = invalid
                stages.provide(root, rows)
                stages.run_stage(root, 4)
                item = stages.state(root, 4)["payload"]["checks"][0]
                self.assertFalse(item["visual_verified"])
                if field != "product":
                    self.assertEqual(item["supplied_hashes"][field], invalid)

    def test_omitted_hashes_cannot_hide_a_changed_overview(self):
        root = self.branch()
        stages.provide(root, observations())
        Image.new("RGB", (512, 272), "white").save(root / "app/work/proof-1.png")
        stages.run_stage(root, 4, False)

    def test_absent_boxes_do_not_exempt_the_hydrograph_from_the_audit(self):
        root = self.branch()
        Image.new("RGB", (512, 272), "white").save(root / "app/work/candidate-1.png")
        failed = stages.run_stage(root, 3, False)
        self.assertIn("Protected structure changed", str(failed["uncertainty"]))

    def test_duplicate_ids_across_editions_require_products_and_count_mismatches_per_label(self):
        editions = [wetland_plan(), dict(wetland_plan(), product="inlet.png")]
        root = stages.prepare(self.pool / "editions", {"editions": editions}, source=None)
        plot(row["before"] for row in editions[0]["labels"]).save(root / "input/wetland.png")
        stages.first_stages(root, 2)
        for index, plan in enumerate(editions, 1):
            plot(row["after"] for row in plan["labels"]).save(root / f"app/work/candidate-{index}.png")
        stages.run_stage(root, 3)
        rows = [dict(item, product="flux.png") for item in observations()]
        rows.extend([dict(visual("gas", "CO2"), product="inlet.png"), visual("model", "POMS")])
        stages.provide(root, rows)
        stages.run_stage(root, 4)
        self.assertEqual(stages.state(root, 4)["payload"]["checks"][-1]["reason"], "MISSING_READBACK")
        rows[-1]["product"] = "inlet.png"
        result, audit = release(root, {"labels": rows})
        self.assertFalse(result["all_verified"])
        self.assertEqual((audit["verified_count"], audit["total_labels"]), (2, 4))
        self.assertEqual([item["product"] for item in audit["labels"] if not item["verified"]],
                         ["inlet.png", "inlet.png"])

    def test_unboxed_long_title_keeps_the_scientific_phrase_together(self):
        plan = wetland_plan()
        plan["labels"][0].update(after="Daily CO₂ flux along the upstream wetland transect",
                                  atoms=["CO₂ flux"])
        root = prepare_raster(self.pool / "title", plan, through=2)
        title = stages.state(root, 2)["payload"]["editions"][0]["labels"][0]
        self.assertIsNone(title["box"])
        self.assertEqual(len(title["lines"]), 2)
        self.assertTrue(any("CO₂ flux" in line for line in title["lines"]))
        self.assertEqual(title["joiner"].join(title["lines"]), title["after"])
        self.assertLessEqual(max(map(len, title["lines"])), 36)

    def test_chinese_edition_keeps_approved_latin_identifiers_without_spurious_warnings(self):
        plan = dict(wetland_plan(), language="zh", glossary={"POMs": "POMs"}, labels=[
            {"id": "rain", "before": "Antecedent precipitation index", "after": "API"},
            {"id": "fit", "before": "DIC", "after": "DIC", "keep_acronyms": True},
            {"id": "index", "before": "POMs", "after": "POMs"},
            {"id": "unit", "before": "Nitrate concentration", "after": "NO₃⁻ (mg/L)"},
            {"id": "prose", "before": "Wetland transect", "after": "Coastal transect"},
        ])
        root = prepare_raster(self.pool / "terms", plan)
        result, audit = release(root, [visual("rain", "API"), visual("fit", "DIC"),
                                       visual("index", "POMs"), visual("unit", "NO₃⁻ (mg/L)"),
                                       visual("prose", "Coastal transect")])
        self.assertTrue(result["all_verified"])
        self.assertEqual(audit["target_language"], "zh")
        self.assertEqual({w["id"] for w in result["warnings"] if w.get("code") == "RETAINED_LATIN_IDENTIFIER"},
                         {"prose"})

    def test_adjacent_raster_glossary_boxes_warn_and_keep_both_strips(self):
        plan = dict(wetland_plan(), scenario="glossary_translate")
        plan["labels"][0]["box"] = [10, 10, 380, 54]
        plan["labels"][1]["box"] = [10, 53, 380, 94]
        root = prepare_raster(self.pool / "adjacent", plan)
        result, audit = release(root, {"checks": observations()})
        self.assertTrue(audit["all_verified"])
        self.assertIn("LABEL_BOX_OVERLAP", [w.get("code") for w in result["warnings"]])
        self.assertEqual([item["scale"] for item in stages.state(root, 3)["payload"]["drafts"][0]["zooms"]],
                         [3, 3])

    def test_invalid_supplied_coordinates_do_not_fall_back_to_full_canvas(self):
        for name, value in (("box", [-1, 0, 20, 50]), ("box", [0, 1, 2]), ("box_1000", [0, 0, 1001, 50])):
            with self.subTest(name=name, value=value):
                plan = wetland_plan()
                plan["labels"][0][name] = value
                root = prepare_raster(self.pool / (name + str(value[-2])), plan, through=1)
                stages.run_stage(root, 2, False)

    def test_large_overlap_warns_about_label_attribution(self):
        plan = wetland_plan()
        for label in plan["labels"]:
            label["box"] = [10, 10, 380, 95]
        root = prepare_raster(self.pool / "collision", plan, through=2)
        plot(row["after"] for row in plan["labels"]).save(root / "app/work/candidate-1.png")
        result = stages.run_stage(root, 3)
        self.assertIn("LABEL_BOX_OVERLAP", [w.get("code") for w in result["warnings"]])

    def test_vector_requires_boxes_and_discloses_multiple_vlm_misreads(self):
        plan = stages.edition()
        del plan["labels"][0]["box"]
        root = stages.prepare(self.pool / "svg-no-regions", plan)
        stages.run_stage(root, 1)
        stages.run_stage(root, 2, False)
        root = stages.prepare(self.pool / "svg-proof", stages.edition())
        stages.first_stages(root, 3)
        stages.provide(root, [visual("title", "Relative CO2 uptake"), visual("metal", "Cu")])
        stages.run_stage(root, 4)
        result = stages.run_stage(root, 5)
        self.assertEqual(result["verified_count"], 0)
        self.assertFalse(result["visual_verified"])
