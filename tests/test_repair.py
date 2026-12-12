import json
import os
import struct
import sys
import tempfile
import unittest

os.environ["HOME"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from wpelib import repair  # noqa: E402


def build_pkg(path, files, header=b"PKGV0001"):
    names = list(files)
    out = bytearray(struct.pack("<I", len(header)) + header + struct.pack("<I", len(names)))
    off = 0
    for n in names:
        nb = n.encode()
        out += struct.pack("<I", len(nb)) + nb + struct.pack("<II", off, len(files[n]))
        off += len(files[n])
    for n in names:
        out += files[n]
    with open(path, "wb") as f:
        f.write(out)


class PkgTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.pkg = os.path.join(self.dir, "scene.pkg")

    def test_unpack_repack_roundtrip(self):
        files = {"scene.json": b'{"objects": []}', "a/b.bin": b"\x00\x01\x02", "empty": b""}
        build_pkg(self.pkg, files)
        with open(self.pkg, "rb") as f:
            original = f.read()
        header, entries, raw = repair._unpack(self.pkg)
        self.assertEqual(header, b"PKGV0001")
        self.assertEqual(raw, files)
        repair._repack(self.pkg, header, entries, raw)
        with open(self.pkg, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_repack_changed_size(self):
        build_pkg(self.pkg, {"scene.json": b"{}", "x": b"123"})
        header, entries, raw = repair._unpack(self.pkg)
        raw["scene.json"] = b'{"objects": [1, 2, 3]}'
        repair._repack(self.pkg, header, entries, raw)
        _, _, raw2 = repair._unpack(self.pkg)
        self.assertEqual(raw2, raw)


class AtomicRepackTest(unittest.TestCase):
    def test_failed_replace_keeps_original(self):
        from unittest import mock
        d = tempfile.mkdtemp()
        pkg = os.path.join(d, "scene.pkg")
        build_pkg(pkg, {"scene.json": b"{}"})
        with open(pkg, "rb") as f:
            before = f.read()
        header, entries, raw = repair._unpack(pkg)
        raw["scene.json"] = b'{"changed": true}'
        with mock.patch("os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                repair._repack(pkg, header, entries, raw)
        with open(pkg, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(os.listdir(d), ["scene.pkg"])


class SceneProjectionTest(unittest.TestCase):
    def test_missing_or_incomplete_projection_gets_auto(self):
        for general in ({}, {"orthogonalprojection": {}}, {"orthogonalprojection": {"width": 1920}},
                        {"orthogonalprojection": {"width": 0, "height": 1080}},
                        {"orthogonalprojection": {"width": "1920", "height": 1080}}):
            scene = {"general": dict(general)}
            self.assertTrue(repair._fix_scene_projection(scene), general)
            self.assertIs(scene["general"]["orthogonalprojection"]["auto"], True)

    def test_valid_or_auto_projection_untouched(self):
        for proj in ({"width": 1920, "height": 1080}, {"auto": True}, {"auto": True, "width": 5}):
            scene = {"general": {"orthogonalprojection": dict(proj)}}
            self.assertFalse(repair._fix_scene_projection(scene))
            self.assertEqual(scene["general"]["orthogonalprojection"], proj)

    def test_garbage_scene(self):
        for scene in ({}, [], {"general": []}, None):
            self.assertFalse(repair._fix_scene_projection(scene))

    def test_attempt_repair_rewrites_pkg_and_is_idempotent(self):
        d = tempfile.mkdtemp()
        old = repair.WORKSHOP_DIR
        repair.WORKSHOP_DIR = d
        try:
            os.mkdir(os.path.join(d, "7"))
            pkg = os.path.join(d, "7", "scene.pkg")
            build_pkg(pkg, {"scene.json": json.dumps({"general": {}, "objects": []}).encode()})
            ok, msg = repair.attempt_repair("7")
            self.assertTrue(ok, msg)
            _, _, raw = repair._unpack(pkg)
            self.assertIs(json.loads(raw["scene.json"])["general"]["orthogonalprojection"]["auto"], True)
            self.assertTrue(os.path.isfile(pkg + ".bak_original"))
            self.assertFalse(repair.attempt_repair("7")[0])
        finally:
            repair.WORKSHOP_DIR = old


class ProjectJsonTest(unittest.TestCase):
    def combo(self, **kw):
        return {"type": "combo", "text": "x", **kw}

    def test_fix_properties(self):
        data = {"general": {"properties": {
            "noval": self.combo(index=1, options=["a", "b"]),
            "nodictval": self.combo(index=0, options=[{"label": "L", "value": 7}]),
            "bool": self.combo(value=True, options=[{"label": "on", "value": True}, {"label": "off", "value": False}]),
            "ok": self.combo(value="cover", options=[{"label": "c", "value": "cover"}]),
            "slider": {"type": "slider", "value": "50", "min": "0", "max": 100},
            "slider_f": {"type": "slider", "value": "1.5"},
            "text": {"type": "text", "value": None},
        }}}
        n = repair._fix_project_properties(data)
        p = data["general"]["properties"]
        self.assertEqual(p["noval"]["value"], "b")
        self.assertEqual(p["nodictval"]["value"], "7")
        self.assertEqual(p["nodictval"]["options"][0]["value"], "7")
        self.assertEqual(p["bool"]["value"], "true")
        self.assertEqual([o["value"] for o in p["bool"]["options"]], ["true", "false"])
        self.assertEqual(p["ok"]["value"], "cover")
        self.assertEqual((p["slider"]["value"], p["slider"]["min"], p["slider"]["max"]), (50, 0, 100))
        self.assertEqual(p["slider_f"]["value"], 1.5)
        self.assertIsNone(p["text"]["value"])
        self.assertEqual(n, 9)
        self.assertEqual(repair._fix_project_properties(data), 0)  # idempotente

    def test_garbage_is_ignored(self):
        for data in ({}, [], {"general": []}, {"general": {"properties": {"a": 5}}},
                     {"general": {"properties": {"a": {"type": "combo", "options": "x", "index": "y"}}}}):
            self.assertEqual(repair._fix_project_properties(data), 0)

    def test_attempt_repair_rewrites_project_with_backup_and_respects_flag(self):
        d = tempfile.mkdtemp()
        old = repair.WORKSHOP_DIR
        repair.WORKSHOP_DIR = d
        try:
            os.mkdir(os.path.join(d, "9"))
            path = os.path.join(d, "9", "project.json")
            original = {"type": "web", "title": "T\u00edtulo \u5c45\u4e2d",
                        "general": {"properties": {"p": self.combo(value=True, options=[])}}}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(original, f)
            ok, _ = repair.attempt_repair("9", fix_project=False)
            self.assertFalse(ok)
            ok, msg = repair.attempt_repair("9")
            self.assertTrue(ok, msg)
            with open(path, encoding="utf-8") as f:
                fixed = json.load(f)
            self.assertEqual(fixed["general"]["properties"]["p"]["value"], "true")
            self.assertEqual(fixed["title"], original["title"])
            with open(path + ".bak_original", encoding="utf-8") as f:
                self.assertEqual(json.load(f), original)
            self.assertFalse(repair.attempt_repair("9")[0])  # ya reparado
        finally:
            repair.WORKSHOP_DIR = old


class LockTest(unittest.TestCase):
    def test_concurrent_repairs_are_serialized_and_intact(self):
        import threading
        d = tempfile.mkdtemp()
        old = repair.WORKSHOP_DIR
        repair.WORKSHOP_DIR = d
        try:
            os.mkdir(os.path.join(d, "1"))
            pkg = os.path.join(d, "1", "scene.pkg")
            scene = {"objects": [{"text": {}, "padding": "8.0 8.0"}]}
            build_pkg(pkg, {"scene.json": json.dumps(scene).encode(), "x.bin": b"\x00" * 1000})
            with open(pkg, "rb") as f:
                original = f.read()
            results = []
            threads = [threading.Thread(target=lambda: results.append(repair.attempt_repair("1"))) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(sum(1 for ok, _ in results if ok), 1)  # solo uno repara
            with open(pkg + ".bak_original", "rb") as f:
                self.assertEqual(f.read(), original)  # el backup es el original intacto
            _, _, raw = repair._unpack(pkg)
            self.assertEqual(raw["x.bin"], b"\x00" * 1000)
            self.assertEqual(sorted(os.listdir(os.path.join(d, "1"))), ["scene.pkg", "scene.pkg.bak_original"])
        finally:
            repair.WORKSHOP_DIR = old


class UndoRepairTest(unittest.TestCase):
    SCENE = {"objects": [{"text": {}, "padding": "8.0 8.0"}]}

    def setUp(self):
        from wpelib import config
        self.config = config
        self.dir = tempfile.mkdtemp()
        self._old = (repair.WORKSHOP_DIR, config.CONF_DIR)
        repair.WORKSHOP_DIR = self.dir
        config.CONF_DIR = tempfile.mkdtemp()
        os.mkdir(os.path.join(self.dir, "1"))
        self.pkg = os.path.join(self.dir, "1", "scene.pkg")
        build_pkg(self.pkg, {"scene.json": json.dumps(self.SCENE).encode()})
        with open(self.pkg, "rb") as f:
            self.original = f.read()

    def tearDown(self):
        repair.WORKSHOP_DIR, self.config.CONF_DIR = self._old

    def test_repairs_are_listed_with_their_summary(self):
        self.assertEqual(repair.list_repairs(), [])
        ok, _ = repair.attempt_repair("1")
        self.assertTrue(ok)
        entries = repair.list_repairs()
        self.assertEqual([(e["id"], e["files"]) for e in entries], [("1", ["scene.pkg"])])
        self.assertIn("padding", entries[0]["summary"])

    def test_undo_restores_the_exact_original_and_disables_auto_repair(self):
        repair.attempt_repair("1")
        with open(self.pkg, "rb") as f:
            self.assertNotEqual(f.read(), self.original)
        ok, msg = repair.undo_repair("1")
        self.assertTrue(ok, msg)
        with open(self.pkg, "rb") as f:
            self.assertEqual(f.read(), self.original)
        self.assertFalse(os.path.exists(self.pkg + ".bak_original"))
        self.assertEqual(repair.list_repairs(), [])
        self.assertIn("1", repair.repairs_disabled())
        # la reparación automática ya no lo toca...
        changed, why = repair.attempt_repair("1", automatic=True)
        self.assertFalse(changed)
        self.assertIn("deshizo", why)
        with open(self.pkg, "rb") as f:
            self.assertEqual(f.read(), self.original)
        # ...pero el usuario puede repararlo a mano, y eso lo reactiva
        changed, _ = repair.attempt_repair("1")
        self.assertTrue(changed)
        self.assertNotIn("1", repair.repairs_disabled())

    def test_undo_without_backup_or_with_bad_id(self):
        self.assertFalse(repair.undo_repair("1")[0])
        self.assertFalse(repair.undo_repair("999")[0])
        self.assertFalse(repair.undo_repair("../etc")[0])

    def test_undo_project_json_too(self):
        project = os.path.join(self.dir, "1", "project.json")
        with open(project, "w") as f:
            f.write('{"original": true}')
        with open(project + ".bak_original", "w") as f:
            f.write('{"original": true}')
        with open(project, "w") as f:
            f.write('{"repaired": true}')
        ok, _ = repair.undo_repair("1")
        self.assertTrue(ok)
        with open(project) as f:
            self.assertEqual(json.load(f), {"original": True})

    def test_repair_all_skips_wallpapers_whose_repair_was_undone(self):
        repair.attempt_repair("1")
        repair.undo_repair("1")
        repaired, total = repair.attempt_repair_all()
        self.assertEqual((repaired, total), ([], 1))


class RepairTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self._old = repair.WORKSHOP_DIR
        repair.WORKSHOP_DIR = self.dir
        os.mkdir(os.path.join(self.dir, "1"))
        self.pkg = os.path.join(self.dir, "1", "scene.pkg")

    def tearDown(self):
        repair.WORKSHOP_DIR = self._old

    def test_fix_vector_padding(self):
        scene = {"objects": [{"text": {}, "padding": "32.00000 16.00000"}, {"text": {}, "padding": 5}]}
        self.assertEqual(repair._fix_vector_padding(scene), 1)
        self.assertEqual(scene["objects"][0]["padding"], 32.0)
        self.assertEqual(scene["objects"][1]["padding"], 5)

    def test_attempt_repair_fixes_and_backs_up(self):
        scene = {"objects": [{"text": {}, "padding": "8.0 8.0"}]}
        build_pkg(self.pkg, {"scene.json": json.dumps(scene).encode()})
        ok, msg = repair.attempt_repair("1")
        self.assertTrue(ok, msg)
        self.assertTrue(os.path.isfile(self.pkg + ".bak_original"))
        _, _, raw = repair._unpack(self.pkg)
        self.assertEqual(json.loads(raw["scene.json"])["objects"][0]["padding"], 8.0)
        ok2, _ = repair.attempt_repair("1")
        self.assertFalse(ok2)

    def test_nothing_to_repair_leaves_file_untouched(self):
        build_pkg(self.pkg, {"scene.json": b'{"objects": []}'})
        with open(self.pkg, "rb") as f:
            before = f.read()
        ok, _ = repair.attempt_repair("1")
        self.assertFalse(ok)
        with open(self.pkg, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(self.pkg + ".bak_original"))

    def test_audio_shader_repair_is_exact_backed_up_and_idempotent(self):
        import hashlib
        from unittest import mock
        raw = b"// fixture\n" * 69 + b"#endif\n" + b"void main() {}\n"
        files = {"scene.json": b'{"objects": []}',
                 repair._AUDIO_BARS_SHADER: raw, "unrelated.bin": b"\x00\xff"}
        build_pkg(self.pkg, files)
        with open(self.pkg, "rb") as f:
            original = f.read()
        with mock.patch.object(repair, "_AUDIO_BARS_BROKEN_SHA256", hashlib.sha256(raw).hexdigest()):
            ok, msg = repair.attempt_repair("1")
            self.assertTrue(ok, msg)
            self.assertIn("barras de audio", msg)
            self.assertFalse(repair.attempt_repair("1")[0])
        with open(self.pkg + ".bak_original", "rb") as f:
            self.assertEqual(f.read(), original)
        _, _, actual = repair._unpack(self.pkg)
        self.assertEqual(actual[repair._AUDIO_BARS_SHADER], b"// fixture\n" * 69 + b"void main() {}\n")
        self.assertEqual(actual["scene.json"], files["scene.json"])
        self.assertEqual(actual["unrelated.bin"], files["unrelated.bin"])

    def test_unknown_audio_shader_is_not_changed(self):
        files = {repair._AUDIO_BARS_SHADER: b"#endif\n"}
        before = dict(files)
        self.assertFalse(repair._fix_audio_bars_shader(files))
        self.assertEqual(files, before)

    def test_backup_failure_prevents_pkg_modification(self):
        from unittest import mock
        build_pkg(self.pkg, {"scene.json": b'{"objects": [{"text": {}, "padding": "8 8"}]}'})
        with open(self.pkg, "rb") as f:
            original = f.read()
        with mock.patch.object(repair, "_backup_once", side_effect=OSError("disk full")):
            ok, msg = repair.attempt_repair("1")
        self.assertFalse(ok)
        self.assertIn("copia original", msg)
        with open(self.pkg, "rb") as f:
            self.assertEqual(f.read(), original)

    def test_fragment_fixes_keep_varyings_and_texel_sizes(self):
        import hashlib
        from unittest import mock
        names = list(repair._KNOWN_FRAGMENT_HASHES)
        files = {
            names[0]: b"varying vec2 v_TexCoord;\nvoid main() {\nv_TexCoord.y = 1.0-v_TexCoord.y;\n}",
            names[1]: b"varying vec4 v_TexCoord;\nvec2 uv = v_TexCoord + vec2(v_TexCoord.z, v_TexCoord.w);",
            names[2]: b"varying vec2 v_TexCoord;\nvec2 fragPos = v_TexCoord;",
            names[3]: b"varying vec2 v_TexCoord;\nvoid helper() {v_TexCoord.x += 1.;}\nvoid main() {vec2 waveCoord = v_TexCoord; helper();}",
        }
        digests = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
        with mock.patch.object(repair, "_KNOWN_FRAGMENT_HASHES", digests):
            self.assertEqual(len(repair._fix_known_fragment_shaders(files)), 4)
            self.assertEqual(repair._fix_known_fragment_shaders(files), [])
        self.assertIn(b"varying vec2 v_TexCoord;", files[names[0]])
        self.assertIn(b"audioCoord = v_TexCoord.xy;", files[names[0]])
        self.assertIn(b"audioCoord.y = 1.0-audioCoord.y;", files[names[0]])
        self.assertIn(b"v_TexCoord.xy + vec2(v_TexCoord.z, v_TexCoord.w)", files[names[1]])
        self.assertIn(b"vec2 fragPos = v_TexCoord.xy;", files[names[2]])
        self.assertIn(b"helper() {audioCoord.x += 1.;}", files[names[3]])
        self.assertIn(b"float waveCoord = 0.0;", files[names[3]])

    def test_known_fragments_are_reused_across_workshop_ids(self):
        import hashlib
        from unittest import mock
        name = "shaders/workshop/999999/effects/test_shader.frag"
        raw = b"varying vec2 v_TexCoord;\nvec2 fragPos = v_TexCoord;"
        digest = hashlib.sha256(raw).hexdigest()
        files = {name: raw, "custom/test_shader.frag": raw}
        registry = {"shaders/workshop/1/effects/test_shader.frag": digest}
        with mock.patch.object(repair, "_KNOWN_FRAGMENT_HASHES", registry):
            self.assertEqual(repair._fix_known_fragment_shaders(files), ["test_shader.frag"])
        self.assertIn(b"v_TexCoord.xy;", files[name])
        self.assertEqual(files["custom/test_shader.frag"], raw)

    def test_audio_vertex_variants_are_reused_across_workshop_ids(self):
        import hashlib
        from unittest import mock
        raw = b"// fixture\n" * 69 + b"#endif\nvoid main() {}"
        files = {f"shaders/workshop/{wid}/effects/Simple_Audio_Bars.vert": raw for wid in (1, 2)}
        files["custom/Simple_Audio_Bars.vert"] = raw
        with mock.patch.object(repair, "_AUDIO_BARS_BROKEN_SHA256", hashlib.sha256(raw).hexdigest()):
            self.assertTrue(repair._fix_audio_bars_shader(files))
            self.assertFalse(repair._fix_audio_bars_shader(files))
        self.assertEqual(files["custom/Simple_Audio_Bars.vert"], raw)
        self.assertNotIn(b"#endif", files["shaders/workshop/2/effects/Simple_Audio_Bars.vert"])

    def test_oscilloscope_uniform_initializers_run_inside_main(self):
        import hashlib
        from unittest import mock
        name = "shaders/workshop/1/effects/audio_responsive_oscilloscope.frag"
        raw = (b"const vec2 userBalance = vec2(freqBalance);\n"
               b"const float lowBalanceMultipier = pow(userBalance.x / userBalance.y, 2.0);\n"
               b"void main() { use(userBalance); }")
        with mock.patch.object(repair, "_KNOWN_FRAGMENT_HASHES", {name: hashlib.sha256(raw).hexdigest()}):
            files = {name: raw}
            self.assertEqual(repair._fix_known_fragment_shaders(files), ["audio_responsive_oscilloscope.frag"])
            self.assertEqual(repair._fix_known_fragment_shaders(files), [])
        head, body = files[name].split(b"void main() {", 1)
        self.assertIn(b"vec2 userBalance;", head)
        self.assertNotIn(b"freqBalance", head)
        self.assertIn(b"userBalance = vec2(freqBalance);", body)
        self.assertLess(body.index(b"userBalance ="), body.index(b"lowBalanceMultipier ="))

    def test_iris_fix_is_exact_and_idempotent(self):
        import hashlib
        from unittest import mock
        name = "shaders/workshop/1/effects/iris_movement__.vert"
        raw = b"// fixture\n" * 92 + b"#endif\nvec2 da = transformedCursorPosition * g_CursorScale;"
        files = {name: raw}
        self.assertFalse(repair._fix_iris_movement_shader(files))
        with mock.patch.object(repair, "_IRIS_BROKEN_SHA256", hashlib.sha256(raw).hexdigest()):
            self.assertTrue(repair._fix_iris_movement_shader(files))
            self.assertFalse(repair._fix_iris_movement_shader(files))
        self.assertNotIn(b"#endif", files[name])
        self.assertIn(b"transformedCursorPosition.xy *", files[name])

    def test_unknown_fragment_versions_are_untouched(self):
        files = {name: b"void main() {}" for name in repair._KNOWN_FRAGMENT_HASHES}
        before = dict(files)
        self.assertEqual(repair._fix_known_fragment_shaders(files), [])
        self.assertEqual(files, before)

    def test_video_color_grading_and_bool_int_audio_bars_repairs(self):
        import hashlib
        from unittest import mock
        f_video = "shaders/workshop/3605510527/effects/video.frag"
        f_cg = "shaders/workshop/2795521260/effects/color_grading.frag"
        f_ab = "shaders/workshop/2724617030/effects/Simple_Audio_Bars.frag"
        raw_v = b"return clamp(0., 1., g_AudioSpectrum64Left[barID / 4][barID % 4]);"
        raw_cg = b"const float cosAngle = cos(radians(u_hueShift));"
        raw_ab = (
            b"barLeft *= isLeftChannel; barRight *= isRightChannel;\n"
            b"bar *= shapeCoord.x > 0.0 && shapeCoord.x * sign(endAngle - startAngle) < 1.0;"
        )
        files = {f_video: raw_v, f_cg: raw_cg, f_ab: raw_ab}
        hashes = {
            f_video: hashlib.sha256(raw_v).hexdigest(),
            f_cg: hashlib.sha256(raw_cg).hexdigest(),
        }
        with mock.patch.object(repair, "_KNOWN_FRAGMENT_HASHES", hashes), \
             mock.patch.object(repair, "_AUDIO_BARS_BOOL_INT_HASHES", {hashlib.sha256(raw_ab).hexdigest()}):
            self.assertEqual(sorted(repair._fix_known_fragment_shaders(files)),
                             ["Simple_Audio_Bars.frag", "color_grading.frag", "video.frag"])
            self.assertEqual(repair._fix_known_fragment_shaders(files), [])
        self.assertIn(b"g_AudioSpectrum64Left[int(barID)]", files[f_video])
        self.assertIn(b"float cosAngle = cos(radians(u_hueShift));", files[f_cg])
        self.assertNotIn(b"const float cosAngle", files[f_cg])
        self.assertIn(b"barLeft *= (isLeftChannel ? 1 : 0);", files[f_ab])
        self.assertIn(b"? 1 : 0)", files[f_ab])

    def test_workshop_chromatic_frame_builder_tone_mapping_and_gradient_repairs(self):
        import hashlib
        from unittest import mock
        f_ca = "shaders/workshop/2423877731/effects/chromatic_aberration.frag"
        f_fb = "shaders/workshop/3624642656/effects/frame_builder.frag"
        f_rm = "shaders/workshop/3624642656/effects/rounded_mask.frag"
        f_tm = "shaders/workshop/2795521260/effects/color_grading___tone_mapping.frag"
        f_sc = "shaders/effects/single_color.frag"
        f_co = "shaders/effects/compose.frag"
        f_ggv = "shaders/workshop/3347128360/effects/gradient_generator.vert"
        f_ggf = "shaders/workshop/3347128360/effects/gradient_generator.frag"
        files = {
            f_ca: (
                b"varying vec4 rValue;\r\nvarying vec4 timer;\r\n"
                b"void main() {\r\n"
                b"vec4 scene = texSample2D(g_Texture0, v_TexCoord);\r\n"
                b"vec4 timer = texSample2D(g_Texture0, v_TexCoord);\r\n"
                b"float pointer = g_PointerPosition * u_pointerSpeed;\r\n"
                b"v_TexCoord += fmod(g_Time, M_PI_F / 10) * u_shiftSpeed;\r\n"
                b"vec4 rValue = texSample2D(g_Texture0, v_TexCoord.xy - (u_rOffset * timer + pointer));\r\n"
                b"vec3 finalColor = vec4(rValue.r, gValue.g, bValue.b, 0.1);\r\n}"
            ),
            f_fb: b"varying vec4 v_Size.xy;\nvec4 final = outside ? inSmooth : outSmooth;",
            f_rm: b"int isNormal = step(innerSize.x, 0.001) * step(innerSize.y, 0.001);\nreturn (1 - isNormal);",
            f_tm: (
                b"vec3 mul(mat3 m, vec3 color) { return color; }\n"
                b"color = mul(aces_input_matrix, color);\n"
                b"if (INVERTCOLORS) color = pow(color, u_displayGamma);\n"
                b"float mask = texSample2D(g_Texture1, v_TexCoord.xy);\n"
                b"ApplyBlending(BLENDMODE, baseAlbedo.rgb, albedo, mask * albedo.a * u_alpha);"
            ),
            f_sc: b"void main() { gl_FragColor = vec4(v_TexCoord.xy, 0.0, 1.0); }",
            f_co: b"vec3 lightPos = vec3(g_PointerPosition * ratCorr, 1.0);",
            f_ggv: b"varying vec3 v_Colors[NCOLORS];\nvarying vec3 v_ColorSettings[NCOLORS];",
            f_ggf: b"varying vec3 v_Colors[NCOLORS];\nvarying vec3 v_ColorSettings[NCOLORS];",
        }
        hashes = {k: hashlib.sha256(v).hexdigest() for k, v in files.items()}
        with mock.patch.object(repair, "_KNOWN_FRAGMENT_HASHES", hashes):
            fixed = repair._fix_known_fragment_shaders(files)
            self.assertEqual(len(fixed), 8)
            self.assertEqual(repair._fix_known_fragment_shaders(files), [])
        self.assertNotIn(b"varying vec4 rValue;", files[f_ca])
        self.assertIn(b"g_PointerPosition.x * u_pointerSpeed", files[f_ca])
        self.assertIn(b"vec3 finalColor = vec3(rValue.r, gValue.g, bValue.b);", files[f_ca])
        self.assertIn(b"varying vec4 v_Size;", files[f_fb])
        self.assertIn(b"(outside != 0.0)", files[f_fb])
        self.assertIn(b"float isNormal =", files[f_rm])
        self.assertIn(b"(1.0 - isNormal)", files[f_rm])
        self.assertIn(b"vec3 mulMat3(mat3 m, vec3 color)", files[f_tm])
        self.assertIn(b"if (INVERTCOLORS != 0)", files[f_tm])
        self.assertIn(b"texSample2D(g_Texture1, v_TexCoord.xy).r;", files[f_tm])
        self.assertIn(b"varying vec2 v_TexCoord;", files[f_sc])
        self.assertIn(b"g_PointerPosition * ratCorr.xy", files[f_co])
        self.assertIn(b"v_Colors[NCOLORS / 4]", files[f_ggv])
        self.assertIn(b"v_ColorSettings[NCOLORS / 4]", files[f_ggf])

    def test_no_pkg(self):
        os.remove(self.pkg) if os.path.exists(self.pkg) else None
        ok, _ = repair.attempt_repair("1")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
