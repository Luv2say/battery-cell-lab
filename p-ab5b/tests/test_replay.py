import sys; sys.dont_write_bytecode = True
import secrets
import tempfile
from contextlib import contextmanager

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest


SKILL = Path(__file__).resolve().parents[1]
STAGES = ("inventory_deck", "apply_changes", "tile_previews", "audit_revision")
HEADER = """#!/bin/sh
set -eu
skill_dir=${1:-${SKILL_DIR:-.}}
sandbox=${2:-/}
python3 -B - "$sandbox" <<'CHECK_INPUTS'
"""
STAGE_LINE = re.compile(r'python3 -B "\$skill_dir/scripts/([a-z_]+)\.py" --sandbox "\$sandbox"')


@contextmanager
def hydrology_sandbox():
    """Isolate synthetic inputs and clean up even if a check raises."""
    folder = Path(tempfile.gettempdir()) / f"hyd_{secrets.token_hex(6)}"
    folder.mkdir()
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def save(path, obj):
    path.write_bytes((json.dumps(obj, ensure_ascii=False) + "\n").encode())


class Reproduction(unittest.TestCase):
    def test_standalone_python_reproduces_the_evidence_map_and_rejects_changed_inputs(self):
        if __package__:
            from . import test_channel as channel
        else:
            import test_channel as channel
        with hydrology_sandbox() as area:
            root = channel.setup_case(area / "initial", external=True)
            channel.advance(root, 5)
            target = area / "isolated"
            shutil.copytree(root / "input", target / "input")
            launcher = root / "app/output/reproduce.py"
            command = [sys.executable, "-B", str(launcher), "--sandbox", str(target)]
            proc = subprocess.run(command, cwd=target, capture_output=True, timeout=90)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            initial, replay = (channel.load(where / "app/output/evidence_map.json") for where in (root, target))
            for key in ("order", "removed", "source_sha256", "plan_sha256"):
                self.assertEqual(initial[key], replay[key])
            for before, after in zip(initial["pages"], replay["pages"]):
                for key in ("page", "source_page", "slide_part", "changes", "notes"):
                    self.assertEqual(before[key], after[key])
            self.assertEqual(replay["deck_sha256"], channel.code((target / "app/output/revised.pptx").read_bytes()))
            self.assertEqual(channel.load(target / "app/output/result.json")["status"], "completed")
            (target / "input/task.md").write_bytes(b"Different tidal basin")
            failure = subprocess.run(command, cwd=target, capture_output=True, timeout=30)
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn(b"Input differs", failure.stderr)

    def replay(self, launcher, sandbox, env):
        script = launcher.read_bytes().decode("utf-8")
        self.assertTrue(script.startswith(HEADER), "Unexpected replay arguments or input preflight")
        body, marker, tail = script[len(HEADER):].partition("\nCHECK_INPUTS\n")
        self.assertTrue(marker, "Missing preflight terminator")
        compile(body, str(launcher), "exec")
        stages = []
        for line in tail.splitlines():
            match = STAGE_LINE.fullmatch(line)
            self.assertIsNotNone(match, f"Unknown replay command {line!r}")
            stages.append(match.group(1))
        self.assertEqual(tuple(stages), STAGES)

        shell = shutil.which("sh")
        if shell:
            result = subprocess.run([shell, launcher.as_posix(), SKILL.as_posix(), sandbox.as_posix()],
                                    env=env, capture_output=True, timeout=90)
            return result.returncode, result.stderr

        # Execute the generated here-document itself, including hash checks and plan restoration.
        check = subprocess.run([sys.executable, "-B", "-", str(sandbox)], input=(body + "\n").encode(),
                               env=env, capture_output=True, timeout=45)
        errors = check.stderr
        for stage in stages:
            if check.returncode:
                break
            check = subprocess.run([sys.executable, "-B", str(SKILL / "scripts" / (stage + ".py")),
                                    "--sandbox", str(sandbox)], env=env, capture_output=True, timeout=45)
            errors += check.stderr
        return check.returncode, errors

    def test_replay_in_clean_area_with_external_plan_and_input_drift(self):
        with hydrology_sandbox() as area:
            root = Path(area) / "initial batch"
            raw, work = root / "input", root / "app/work"
            raw.mkdir(parents=True)
            work.mkdir(parents=True)
            save(raw / "case.json", {"case_id": "TIDE-605", "output_contract": {"required": ["reach_count"]}})
            (raw / "task.md").write_bytes(b"Retain water temperature units and station IDs.")
            save(work / "revision.json", {"mode": "new", "render": "wireframe", "pages": [
                {"title": "Water temperature at station 007", "lines": ["Dry season 293.15 K", "Wet season 295.15 K"]}]})
            save(work / "field_routes.json", {"reach_count": "page_count"})
            env = dict(os.environ, PYTHONUTF8="1")
            for script in STAGES:
                check = subprocess.run([sys.executable, "-B", str(SKILL / "scripts" / (script + ".py")),
                                        "--sandbox", str(root)], env=env, capture_output=True, timeout=45)
                self.assertEqual(check.returncode, 0, check.stderr.decode())
            recovered = Path(area) / "restored batch"
            shutil.copytree(raw, recovered / "input")
            launcher = root / "app/output/reproduce.sh"
            code, errors = self.replay(launcher, recovered, env)
            self.assertEqual(code, 0, errors.decode())
            self.assertNotIn(b"Warning:", errors)
            a, b = (json.loads((base / "app/output/result.json").read_bytes()) for base in (root, recovered))
            self.assertEqual(b["status"], "completed")
            self.assertEqual(a["pages"], b["pages"])
            self.assertEqual(b["reach_count"], 1)
            for filename in ("revision.json", "field_routes.json"):
                self.assertEqual((work / filename).read_bytes(), (recovered / "app/work" / filename).read_bytes())
            first_gate = recovered / "app/work/gate-1.json"
            before_drift = first_gate.read_bytes()
            (recovered / "input/task.md").write_bytes(b"New request: change units.")
            code, errors = self.replay(launcher, recovered, env)
            self.assertNotEqual(code, 0)
            self.assertIn(b"Input files differ", errors)
            self.assertEqual(first_gate.read_bytes(), before_drift)


if __name__ == "__main__":
    unittest.main()
