from zk.s4_tts import ass_time, close_subtitle_gaps


def _ass_pair(st: float, en: float) -> str:
    return (
        f"Dialogue: 0,{ass_time(st)},{ass_time(en)},Bar,,0,0,0,,x\n"
        f"Dialogue: 1,{ass_time(st)},{ass_time(en)},Sub,,0,0,0,,txt\n"
    )


def test_close_small_gap_keeps_bar_continuous() -> None:
    src = _ass_pair(0.20, 2.50) + _ass_pair(2.55, 4.00)
    out = close_subtitle_gaps(src)
    lines = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")]
    assert lines[0].split(",")[2] == "0:00:02.55"
    assert lines[1].split(",")[2] == "0:00:02.55"
    assert lines[2].split(",")[1] == "0:00:02.55"


def test_keep_real_pause_gap_and_no_overlap() -> None:
    src = _ass_pair(0.20, 2.00) + _ass_pair(2.50, 4.00)
    out = close_subtitle_gaps(src)
    lines = [ln for ln in out.splitlines() if ln.startswith("Dialogue:")]
    assert lines[0].split(",")[2] == "0:00:02.00"
