from share_l import config, dashboard


def test_recover_preserves_existing_file(qapp, monkeypatch, tmp_path):
    for name in ("init_global_hotkeys", "init_tray"):
        monkeypatch.setattr(dashboard.ShareLDashboard, name, lambda self: None)
    monkeypatch.setattr(config, "token_store", lambda: "")
    window = dashboard.ShareLDashboard()
    src = config.get_secure_runtime_dir() / "rec_demo.mp4"
    src.write_bytes(b"original")
    target = tmp_path / src.name
    target.write_bytes(b"existing")
    monkeypatch.setattr(dashboard.QFileDialog, "getOpenFileName", lambda *args: (str(src), ""))
    monkeypatch.setattr(dashboard.QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    monkeypatch.setattr(dashboard.QMessageBox, "information", lambda *args: None)
    window.recover_recording()
    window.deleteLater()
    assert target.read_bytes() == b"existing"
    assert (tmp_path / "rec_demo_2.mp4").read_bytes() == src.read_bytes()
