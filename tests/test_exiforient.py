import pytest
import mobile.exiforient as mod

CASES = [
    ("exo_read_unified", (1,)),
    ("exo_canvas_swap", (1,)),
    ("exo_clear_tag", (1,)),
    ("exo_server_align", (1,)),
    ("exo_missing_default", (1,)),
    ("exo_thumb_same", (1,)),
    ("load_exiforient", (1,)),
    ("build_exiforient", (1,)),
    ("render_exiforient", (1,)),
    ("validate_exiforient", (1,)),
    ("metrics_exiforient", (1,)),
    ("audit_exiforient", (1,)),
    ("fallback_exiforient", (1,)),
    ("determinism_exiforient", (1,)),
    ("replay_exiforient", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
