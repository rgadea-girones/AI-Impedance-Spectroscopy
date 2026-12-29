import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

from PySide6.QtWidgets import QApplication, QWidget

from edge_ai_core import (
    DEFAULT_FREQS_GRID,
    EdgeAIModelBundle,
    METHOD_BISWEEP_GRU,
    METHOD_RBF_SVM,
    METHOD_RESCONV1D,
    build_features_from_z,
    load_eis_dataset,
    predict_batch_offline,
    predict_single_offline,
    train_edge_model,
)
from edge_ai_drt import (
    calibrate_priors_from_experimental,
    generate_synthetic_drt_dataset,
    get_base_priors_for_experiment,
)
from edge_ai_redpitaya import (
    DEFAULT_REMOTE_BASE,
    benchmark_on_redpitaya,
    check_redpitaya_edge_status,
    deploy_to_redpitaya_ssh,
    generate_arm_deploy_package,
    infer_batch_on_redpitaya,
    infer_single_on_redpitaya,
)
from panel_edge_ai import EdgeAIPanel


def _cole_spectrum(freqs: np.ndarray, r0: float, rinf: float, tau: float, alpha: float) -> np.ndarray:
    w = 2.0 * np.pi * freqs
    return rinf + (r0 - rinf) / (1.0 + (1j * w * tau) ** alpha)


def _make_synthetic_dataset(n_per_class: int = 12, yake_5: bool = False, seed: int = 123) -> dict:
    rng = np.random.default_rng(seed)
    freqs = DEFAULT_FREQS_GRID.copy()
    if yake_5:
        specs = [
            ("A", 14500.0, 2100.0, 1.8e-5, 0.78),
            ("B+", 11500.0, 1950.0, 2.4e-5, 0.76),
            ("B", 8800.0, 1800.0, 3.2e-5, 0.74),
            ("B-", 6400.0, 1650.0, 4.4e-5, 0.72),
            ("C", 4200.0, 1500.0, 6.2e-5, 0.70),
        ]
    else:
        specs = [
            ("C0", 14000.0, 2100.0, 2.0e-5, 0.78),
            ("C1", 8200.0, 1750.0, 3.6e-5, 0.74),
            ("C2", 4100.0, 1450.0, 6.5e-5, 0.70),
        ]
    X_list, y_list, lomos, Z_list = [], [], [], []
    class_names = [s[0] for s in specs]
    for cid, (cname, r0, ri, tau, al) in enumerate(specs):
        for i in range(n_per_class):
            z = _cole_spectrum(
                freqs,
                r0 * rng.uniform(0.95, 1.05),
                ri * rng.uniform(0.95, 1.05),
                tau * rng.uniform(0.92, 1.08),
                al * rng.uniform(0.98, 1.02),
            )
            X_list.append(build_features_from_z(z))
            Z_list.append(z)
            y_list.append(cid)
            lomos.append(f"{cname}_L{i % 5}")
    return {
        "X": np.stack(X_list, axis=0).astype(np.float32),
        "Z": np.stack(Z_list, axis=0),
        "y": np.array(y_list, dtype=np.int64),
        "lomos": np.array(lomos),
        "class_names": class_names,
        "freqs_hz": freqs,
        "source_path": "synthetic_test",
    }


def _to_wsl_path(win_path: Path) -> str:
    p = str(win_path.resolve()).replace("\\", "/")
    if len(p) >= 2 and p[1] == ":":
        return f"/mnt/{p[0].lower()}{p[2:]}"
    return p


def _wsl_gcc_available() -> bool:
    try:
        r = subprocess.run(["wsl", "bash", "-lc", "which gcc"], capture_output=True, text=True, timeout=10)
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


def _contar_solapes(contenedor: QWidget) -> list:
    hijos = [
        c for c in contenedor.children()
        if isinstance(c, QWidget) and c.isVisibleTo(contenedor) and c.width() > 0 and c.height() > 0
    ]
    solapes = []
    for i in range(len(hijos)):
        for j in range(i + 1, len(hijos)):
            inter = hijos[i].geometry().intersected(hijos[j].geometry())
            if not inter.isEmpty() and inter.width() > 2 and inter.height() > 2:
                solapes.append((
                    hijos[i].objectName() or type(hijos[i]).__name__,
                    hijos[j].objectName() or type(hijos[j]).__name__,
                ))
    return solapes


# ---------------- Mock Paramiko / VISA para probar flujo SSH Online sin RP fisica ----------------
class _FakeChannel:
    def __init__(self, rc: int = 0):
        self._rc = rc
        self.shutdown_called = False

    def shutdown_write(self):
        self.shutdown_called = True

    def recv_exit_status(self):
        return self._rc


class _FakeStream:
    def __init__(self, data: bytes = b"", rc: int = 0):
        self._buf = io.BytesIO(data)
        self.written = []
        self.channel = _FakeChannel(rc=rc)

    def write(self, text: str):
        self.written.append(text)

    def flush(self):
        pass

    def read(self) -> bytes:
        return self._buf.read()


class _FakeSFTP:
    def __init__(self, uploaded: list):
        self.uploaded = uploaded

    def put(self, local_path: str, remote_path: str):
        self.uploaded.append((Path(local_path).name, remote_path))

    def close(self):
        pass


class _FakeParamikoClient:
    """Simula el SSH de Red Pitaya ejecutando la misma logica que ciaico_edge_infer."""

    def __init__(self, bundle: EdgeAIModelBundle | None = None):
        self.bundle = bundle
        self.uploaded: list[tuple[str, str]] = []
        self.commands: list[str] = []
        self.binary_ready = True

    def open_sftp(self):
        return _FakeSFTP(self.uploaded)

    def exec_command(self, cmd: str, timeout: float = 30.0):
        self.commands.append(cmd)
        stdin_s = _FakeStream()
        if cmd.startswith("mkdir -p") or "make rp" in cmd or "make pc" in cmd:
            return stdin_s, _FakeStream(b"ok\n", rc=0), _FakeStream(b"", rc=0)
        if "test -x" in cmd:
            out = b"READY\n" if self.binary_ready else b"MISSING\n"
            return stdin_s, _FakeStream(out, rc=0), _FakeStream(b"", rc=0)
        if "--bench" in cmd:
            method = self.bundle.method if self.bundle else METHOD_RESCONV1D
            loss_mode = self.bundle.loss_mode if self.bundle else "coral"
            resp = json.dumps({
                "mode": "bench",
                "method": method,
                "loss_mode": loss_mode,
                "iters": 20,
                "mean_ms": 2.41,
                "p50_ms": 2.38,
                "p99_ms": 2.85,
                "pred_id": 0,
            }) + "\n"
            return stdin_s, _FakeStream(resp.encode("utf-8"), rc=0), _FakeStream(b"", rc=0)

        # Para --stdin y --batch-stdin, respondemos tras capturar lo escrito en stdin
        # usando una subclase lazy de stdout que evalua el bundle al hacer read().
        client_ref = self

        class _LazyInferStdout(_FakeStream):
            def read(self_inner) -> bytes:
                payload = "".join(stdin_s.written).strip().split()
                b = client_ref.bundle
                assert b is not None
                if "--batch-stdin" in cmd:
                    n = int(payload[0])
                    vals = np.array([float(x) for x in payload[1:]], dtype=np.float32).reshape(n, len(b.freqs_hz), 4)
                    preds, logits, _ = predict_batch_offline(b, vals)
                    out = {
                        "mode": "online_redpitaya",
                        "method": b.method,
                        "loss_mode": b.loss_mode,
                        "n_samples": n,
                        "preds": preds.tolist(),
                        "logits": logits.tolist(),
                        "latency_ms_total": 2.1 * n,
                        "latency_ms_mean": 2.1,
                    }
                    return (json.dumps(out) + "\n").encode("utf-8")
                vals = np.array([float(x) for x in payload], dtype=np.float32).reshape(1, len(b.freqs_hz), 4)
                preds, logits, _ = predict_batch_offline(b, vals)
                pid = int(preds[0])
                out = {
                    "mode": "online_redpitaya",
                    "method": b.method,
                    "loss_mode": b.loss_mode,
                    "pred_id": pid,
                    "pred_label": b.class_names[pid],
                    "logits": logits[0].tolist(),
                    "latency_ms": 1.85,
                }
                return (json.dumps(out) + "\n").encode("utf-8")

        return stdin_s, _LazyInferStdout(rc=0), _FakeStream(b"", rc=0)


class _FakeVisa:
    def __init__(self, client: _FakeParamikoClient | None = None):
        self.client = client

    def _get_ssh(self):
        if self.client is None:
            raise ConnectionError("Red Pitaya no conectada")
        return SimpleNamespace(_client=self.client)


class EdgeAICoreAndC99Tests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="ciaico_edge_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_load_csv_4p_with_linkk_and_yake_2class_collapse(self):
        ds_yake = _make_synthetic_dataset(n_per_class=4, yake_5=True, seed=7)
        csv_dir = self.tmpdir / "csv_4p"
        csv_dir.mkdir()
        rows = []
        for idx in range(len(ds_yake["y"])):
            cname = ds_yake["class_names"][ds_yake["y"][idx]]
            z = ds_yake["Z"][idx]
            for f_i, z_i in zip(ds_yake["freqs_hz"], z):
                rows.append({
                    "sample_id": ds_yake["lomos"][idx],
                    "quadrant_rep": idx,
                    "yake_grade": cname,
                    "f_Hz": f_i,
                    "Z_re": z_i.real,
                    "Z_im": z_i.imag,
                })
        # Inyectar 1 espectro defectuoso con R <= 0 para verificar rechazo fisico
        for f_i in ds_yake["freqs_hz"]:
            rows.append({
                "sample_id": "BAD_LOMO",
                "quadrant_rep": 999,
                "yake_grade": "C",
                "f_Hz": f_i,
                "Z_re": -50.0,
                "Z_im": -20.0,
            })
        pd.DataFrame(rows).to_csv(csv_dir / "campana_4p.csv", index=False)

        ds5 = load_eis_dataset(csv_dir, use_linkk_filter=True, max_kk_pct=2.5, collapse_yake_2cl=False)
        self.assertEqual(ds5["class_names"], ["A", "B+", "B", "B-", "C"])
        self.assertEqual(ds5["audit"]["passed"], 20)
        self.assertEqual(ds5["audit"]["rejected_r_neg"], 1)

        ds2 = load_eis_dataset(csv_dir, use_linkk_filter=True, max_kk_pct=2.5, collapse_yake_2cl=True)
        self.assertEqual(ds2["class_names"], ["Sin_YAKE(A,B+)", "Con_YAKE(B,B-,C)"])
        self.assertEqual(int((ds2["y"] == 0).sum()), 8)
        self.assertEqual(int((ds2["y"] == 1).sum()), 12)

    def test_train_save_load_c99_and_wsl_parity_all_3_methods(self):
        ds = _make_synthetic_dataset(n_per_class=10, yake_5=False, seed=42)
        has_wsl_gcc = _wsl_gcc_available()

        configs = [
            (METHOD_BISWEEP_GRU, "coral", "split"),
            (METHOD_RESCONV1D, "coral", "split"),
            (METHOD_RESCONV1D, "ce", "split"),
            (METHOD_RBF_SVM, "ce", "group_5fold"),
        ]

        for method, loss_mode, val_scheme in configs:
            with self.subTest(method=method, loss_mode=loss_mode, val_scheme=val_scheme):
                save_dir = self.tmpdir / f"mod_{method}_{loss_mode}"
                res = train_edge_model(
                    ds,
                    method=method,
                    loss_mode=loss_mode,
                    val_scheme=val_scheme,
                    epochs=8,
                    noise_aug_pct=2.0,
                    n_proto=30,
                    save_dir=save_dir,
                )
                bundle = EdgeAIModelBundle.load(save_dir)
                self.assertEqual(bundle.method, method)
                self.assertEqual(bundle.loss_mode, loss_mode)
                self.assertEqual(bundle.class_names, ["C0", "C1", "C2"])

                # Inferencia offline individual y por lote
                single = predict_single_offline(bundle, ds["freqs_hz"], ds["Z"][0])
                self.assertIn(single["pred_label"], bundle.class_names)
                preds_py, logits_py, _ = predict_batch_offline(bundle, ds["X"][:5])
                self.assertEqual(len(preds_py), 5)

                # Generacion de paquete C99 ARM
                deploy_dir = self.tmpdir / f"deploy_{method}_{loss_mode}"
                info = generate_arm_deploy_package(bundle, deploy_dir)
                for fname in ("weights.h", "infer_engine.h", "ciaico_edge_infer.c", "Makefile", "deploy_metadata.json"):
                    self.assertTrue((info["deploy_dir"] / fname).exists())

                if has_wsl_gcc:
                    wsl_dir = _to_wsl_path(deploy_dir)
                    comp = subprocess.run(
                        ["wsl", "bash", "-lc", f"cd '{wsl_dir}' && make pc"],
                        capture_output=True, text=True, timeout=60,
                    )
                    self.assertEqual(comp.returncode, 0, f"Fallo compilando C99 ({method}): {comp.stderr}")

                    # Verificar --stdin (1 muestra)
                    payload_1 = " ".join(f"{float(v):.6f}" for v in ds["X"][0].ravel()) + "\n"
                    run_1 = subprocess.run(
                        ["wsl", "bash", "-lc", f"'{wsl_dir}/ciaico_edge_infer' --stdin"],
                        input=payload_1, capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(run_1.returncode, 0, run_1.stderr)
                    j1 = json.loads(run_1.stdout.strip().splitlines()[-1])
                    self.assertEqual(j1["method"], method)
                    self.assertEqual(j1["loss_mode"], loss_mode)
                    if method in (METHOD_RESCONV1D, METHOD_RBF_SVM):
                        self.assertEqual(int(j1["pred_id"]), int(preds_py[0]))
                        max_diff = float(np.max(np.abs(np.array(j1["logits"]) - logits_py[0])))
                        self.assertLess(max_diff, 1e-3, f"Divergencia logits C99 vs Python en {method}: {max_diff}")

                    # Verificar --batch-stdin (5 muestras)
                    batch_lines = ["5"] + [" ".join(f"{float(v):.6f}" for v in ds["X"][i].ravel()) for i in range(5)]
                    run_b = subprocess.run(
                        ["wsl", "bash", "-lc", f"'{wsl_dir}/ciaico_edge_infer' --batch-stdin"],
                        input="\n".join(batch_lines) + "\n", capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(run_b.returncode, 0, run_b.stderr)
                    jb = json.loads(run_b.stdout.strip().splitlines()[-1])
                    self.assertEqual(jb["n_samples"], 5)
                    if method in (METHOD_RESCONV1D, METHOD_RBF_SVM):
                        self.assertEqual(jb["preds"], preds_py.tolist())

                    # Verificar --bench 30
                    run_bench = subprocess.run(
                        ["wsl", "bash", "-lc", f"'{wsl_dir}/ciaico_edge_infer' --bench 30"],
                        capture_output=True, text=True, timeout=20,
                    )
                    self.assertEqual(run_bench.returncode, 0, run_bench.stderr)
                    jbench = json.loads(run_bench.stdout.strip().splitlines()[-1])
                    self.assertEqual(jbench["iters"], 30)
                    self.assertGreaterEqual(jbench["mean_ms"], 0.0)

    def test_mock_ssh_deploy_online_inference_and_disconnected_guard(self):
        ds = _make_synthetic_dataset(n_per_class=8, yake_5=False, seed=99)
        res = train_edge_model(ds, method=METHOD_RBF_SVM, val_scheme="split", n_proto=20)
        bundle = res["bundle"]
        deploy_dir = self.tmpdir / "deploy_rbf"
        generate_arm_deploy_package(bundle, deploy_dir)

        fake_client = _FakeParamikoClient(bundle=bundle)
        fake_visa = _FakeVisa(fake_client)

        dep = deploy_to_redpitaya_ssh(fake_visa, deploy_dir, remote_base=DEFAULT_REMOTE_BASE)
        self.assertTrue(dep["ok"])
        self.assertEqual(dep["compile_target"], "rp")
        self.assertEqual(len(fake_client.uploaded), 5)

        st = check_redpitaya_edge_status(fake_visa, METHOD_RBF_SVM)
        self.assertTrue(st["ssh_ok"])
        self.assertTrue(st["binary_ready"])

        # Inferencia Online single + paridad exacta con Offline PC
        r_off = predict_single_offline(bundle, ds["freqs_hz"], ds["Z"][0])
        r_on = infer_single_on_redpitaya(fake_visa, bundle, ds["freqs_hz"], ds["Z"][0])
        self.assertEqual(r_on["mode"], "online_redpitaya")
        self.assertEqual(r_on["pred_id"], r_off["pred_id"])
        self.assertEqual(r_on["pred_label"], r_off["pred_label"])

        # Inferencia Online batch (Matriz de Confusion)
        preds_on, _, timing = infer_batch_on_redpitaya(fake_visa, bundle, ds["X"][:6])
        preds_off, _, _ = predict_batch_offline(bundle, ds["X"][:6])
        self.assertEqual(preds_on.tolist(), preds_off.tolist())
        self.assertGreater(timing["arm_mean_ms"], 0.0)

        bench = benchmark_on_redpitaya(fake_visa, METHOD_RBF_SVM, iters=20)
        self.assertEqual(bench["iters"], 20)

        # Desconectado: manejo limpio sin excepcion no controlada en status y ConnectionError en deploy
        st_off = check_redpitaya_edge_status(_FakeVisa(None), METHOD_RBF_SVM)
        self.assertFalse(st_off["ssh_ok"])
        with self.assertRaises(ConnectionError):
            deploy_to_redpitaya_ssh(_FakeVisa(None), deploy_dir)


class EdgeAIPanelUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmpdir = Path(tempfile.mkdtemp(prefix="ciaico_edge_ui_"))
        self.ds = _make_synthetic_dataset(n_per_class=8, yake_5=False, seed=11)
        z0 = self.ds["Z"][0]
        self.sd = SimpleNamespace(
            def_cfg={"io_h5file_name": ""},
            freq=self.ds["freqs_hz"].copy(),
            Z_mod_data=np.abs(z0),
            Z_fase_data=np.degrees(np.angle(z0)),
            R_data=z0.real,
            X_data=z0.imag,
        )
        res = train_edge_model(self.ds, method=METHOD_RBF_SVM, val_scheme="split", n_proto=20)
        self.bundle_rbf = res["bundle"]
        self.fake_client = _FakeParamikoClient(bundle=self.bundle_rbf)
        self.fake_visa = _FakeVisa(self.fake_client)

        self.panel = EdgeAIPanel(self.sd, visa=self.fake_visa, backend=None)
        self.panel.resize(1440, 860)
        self.panel.show()
        self.app.processEvents()

    def tearDown(self):
        self.panel.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_drt_calibration_from_csv_and_synthetic_npz_generation(self):
        ds_c = _make_synthetic_dataset(n_per_class=4, yake_5=False, seed=31)
        csv_dir = self.tmpdir / "exp_c012_csv"
        csv_dir.mkdir()
        rows = []
        for idx in range(len(ds_c["y"])):
            cname = ds_c["class_names"][ds_c["y"][idx]]
            for f_i, z_i in zip(ds_c["freqs_hz"], ds_c["Z"][idx]):
                rows.append({
                    "sample_id": ds_c["lomos"][idx],
                    "quadrant_rep": idx,
                    "cycle_class": cname,
                    "f_Hz": f_i,
                    "Z_re": z_i.real,
                    "Z_im": z_i.imag,
                })
        pd.DataFrame(rows).to_csv(csv_dir / "exp_4p.csv", index=False)

        base_p = get_base_priors_for_experiment("descongelaciones")
        cal_json = self.tmpdir / "priors_cal.json"
        cal = calibrate_priors_from_experimental(
            source_path=csv_dir,
            base_priors=base_p,
            state_map_str="0:C0,2:C1,4:C2",
            fmin_hz=500.0,
            fmax_hz=1_000_000.0,
            max_kk_rms_pct=2.5,
            out_json_path=cal_json,
        )
        self.assertTrue(cal_json.exists())
        self.assertEqual(cal["report"]["passed"], 12)
        self.assertGreater(cal["report"]["classes"]["C0"]["dR_beta_mean"], cal["report"]["classes"]["C2"]["dR_beta_mean"])

        out_npz = self.tmpdir / "syn_cal.npz"
        gen = generate_synthetic_drt_dataset(
            cal["priors"], n_per_class=15, n_freqs=100, out_npz_path=out_npz, seed=7
        )
        self.assertTrue(out_npz.exists())
        self.assertEqual(gen["n_samples"], 45)
        ds_loaded = load_eis_dataset(out_npz)
        self.assertEqual(ds_loaded["X"].shape, (45, 100, 4))
        self.assertEqual(ds_loaded["class_names"], ["C0", "C1", "C2"])

    def test_custom_experiment_auto_discovers_classes_without_json(self):
        ds_c = _make_synthetic_dataset(n_per_class=3, yake_5=False, seed=55)
        rename = {"C0": "NORMAL", "C1": "WOODY", "C2": "SPAGHETTI"}
        csv_dir = self.tmpdir / "custom_miopatia_csv"
        csv_dir.mkdir()
        rows = []
        for idx in range(len(ds_c["y"])):
            cname = rename[ds_c["class_names"][ds_c["y"][idx]]]
            for f_i, z_i in zip(ds_c["freqs_hz"], ds_c["Z"][idx]):
                rows.append({
                    "sample_id": f"P_{idx}",
                    "clase": cname,
                    "f_Hz": f_i,
                    "Z_re": z_i.real,
                    "Z_im": z_i.imag,
                })
        pd.DataFrame(rows).to_csv(csv_dir / "miopatia_custom.csv", index=False)

        cal_json = self.tmpdir / "priors_custom.json"
        cal = calibrate_priors_from_experimental(
            source_path=csv_dir,
            base_priors=None,
            state_map_str="0:NORMAL,1:WOODY,2:SPAGHETTI",
            fmin_hz=500.0,
            fmax_hz=1_000_000.0,
            max_kk_rms_pct=2.5,
            out_json_path=cal_json,
            auto_discover_classes=True,
        )
        self.assertTrue(cal_json.exists())
        self.assertEqual(list(cal["priors"]["classes"].keys()), ["NORMAL", "WOODY", "SPAGHETTI"])
        out_npz = self.tmpdir / "syn_custom.npz"
        gen = generate_synthetic_drt_dataset(cal["priors"], n_per_class=10, n_freqs=100, out_npz_path=out_npz, seed=9)
        self.assertEqual(gen["class_names"], ["NORMAL", "WOODY", "SPAGHETTI"])
        self.assertEqual(gen["n_samples"], 30)

    def test_three_method_tabs_exist_and_no_widget_overlap(self):
        self.assertEqual(self.panel.tabs.count(), 4)
        self.assertEqual(self.panel.tabs.tabText(0), "Calibrado DRT")
        self.assertEqual(self.panel.tabs.tabText(1), "BiSweep-GRU (8+8)")
        self.assertEqual(self.panel.tabs.tabText(2), "ResConv1D-LiteRT")
        self.assertEqual(self.panel.tabs.tabText(3), "RBF-SVM (Clásico)")
        self.assertEqual(_contar_solapes(self.panel), [])
        for idx in range(4):
            self.panel.tabs.setCurrentIndex(idx)
            self.app.processEvents()
            tab = self.panel.tabs.currentWidget()
            self.assertEqual(_contar_solapes(tab), [], f"Solape detectado en pestaña {idx}")
            self.assertEqual(
                tab.scroll.horizontalScrollBar().maximum(),
                0,
                f"Scroll horizontal innecesario en pestaña {idx}",
            )
            self.assertLessEqual(
                tab.scroll.widget().minimumSizeHint().width(),
                tab.scroll.viewport().width(),
                f"Contenido más ancho que viewport en pestaña {idx}",
            )

    def test_offline_online_live_inference_batch_cm_and_auto_hook(self):
        self.panel.tabs.setCurrentIndex(3)  # RBF-SVM
        tab = self.panel.tab_rbf_svm
        tab.cargar_bundle(self.bundle_rbf)

        # 1. Guardar modelo con nombre personalizado y recargar
        custom_model_dir = self.tmpdir / "mi_modelo_rbf_guardado"
        saved = tab.guardar_modelo_en(custom_model_dir)
        self.assertTrue((saved / "modelo_ciaico.json").exists())
        self.assertIn(str(custom_model_dir), tab.lbl_modelo_estado.text())
        reloaded = EdgeAIModelBundle.load(saved)
        tab.cargar_bundle(reloaded)

        # 2. Offline PC
        self.panel.rb_offline.setChecked(True)
        r_off = tab.clasificar_medida_actual(silencioso=True)
        self.assertIsNotNone(r_off)
        self.assertEqual(r_off["mode"], "offline_pc")
        self.assertIn(r_off["pred_label"], self.panel.tab_rbf_svm.lbl_pred_clase.text())

        # 2. Online Edge ARM (Mock SSH)
        self.panel.rb_online.setChecked(True)
        r_on = tab.clasificar_medida_actual(silencioso=True)
        self.assertIsNotNone(r_on)
        self.assertEqual(r_on["mode"], "online_redpitaya")
        self.assertEqual(r_on["pred_id"], r_off["pred_id"])

        # 3. Auto-clasificar al llegar nueva medida desde BACK_END
        self.panel.chk_auto_clasificar.setChecked(True)
        self.panel.on_nueva_medida()
        self.assertIn("Predicción:", tab.lbl_pred_clase.text())

        # 4. Evaluar lote (.npz) -> Matriz de Confusión
        npz_path = self.tmpdir / "test_lote.npz"
        np.savez(
            npz_path,
            freqs_hz=self.ds["freqs_hz"],
            Z_meas_re=self.ds["Z"].real,
            Z_meas_im=self.ds["Z"].imag,
            class_id=self.ds["y"],
            class_names=np.array(self.ds["class_names"]),
        )
        self.panel.cmb_fuente.setCurrentIndex(3)
        self.panel.txt_ruta_datos.setText(str(npz_path))
        metrics = tab.evaluar_lote(mostrar_dialogos=False)
        self.assertIsNotNone(metrics)
        self.assertGreater(metrics["accuracy"], 0.85)


    def test_experiment_selector_isolates_freeze_thaw_and_yake(self):
        # 0: Descongelaciones (mapeo oculto, sin agrupacion YAKE)
        self.panel.cmb_experimento.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(self.panel.experimento_slug(), "descongelaciones")
        self.assertFalse(self.panel.txt_state_map.isVisible())
        self.panel.txt_ruta_datos.setText("dummy.hdf")
        cfg0 = self.panel.obtener_config_dataset()
        self.assertEqual(cfg0["state_map_str"], "0:C0,2:C1,4:C2")
        self.assertFalse(cfg0["collapse_yake_2cl"])

        # 2: YAKE 2 clases (mapeo oculto, collapse_yake_2cl=True, carpeta y ruta RP separadas)
        self.panel.cmb_experimento.setCurrentIndex(2)
        self.app.processEvents()
        self.assertEqual(self.panel.experimento_slug(), "yake_2clases")
        self.assertFalse(self.panel.txt_state_map.isVisible())
        cfg2 = self.panel.obtener_config_dataset()
        self.assertTrue(cfg2["collapse_yake_2cl"])
        self.assertTrue(self.panel.remote_base_actual().endswith("/yake_2clases"))

        # 3: Personalizado (muestra campo de mapeo manual sin solapes)
        self.panel.cmb_experimento.setCurrentIndex(3)
        self.app.processEvents()
        self.assertTrue(self.panel.txt_state_map.isVisible())
        self.assertEqual(_contar_solapes(self.panel), [])


if __name__ == "__main__":
    unittest.main()
