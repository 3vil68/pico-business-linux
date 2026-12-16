# SPDX-License-Identifier: AGPL-3.0-or-later
"""Use only synthetic sysfs and DRM fixtures, no real device access."""
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
from public_gpu import select_gpu

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    dri = root / 'dri'
    dri.mkdir()
    def choose(path=None):
        return select_gpu(path, dri=dri, drm=root, accessible=lambda node: node.is_file())
    def fake(index, vendor, vram):
        node = dri / f'renderD{index}'
        node.touch()
        hw = root / node.name / 'device'
        hw.mkdir(parents=True)
        (hw / 'vendor').write_text(vendor)
        (hw / 'mem_info_vram_total').write_text(str(vram))
        return str(node)
    def rejected(path=None):
        try:
            choose(path)
        except ValueError:
            return
        raise AssertionError('unexpected GPU accepted')
    rejected()
    other = fake(128, '0x8086', 12345)
    rejected()
    integrated = fake(129, '0x1002', 4)
    assert choose() == integrated
    discrete = fake(130, '0x1002', 16)
    assert choose() == discrete
    assert choose(integrated) == integrated
    alias = root / 'render-alias'
    alias.symlink_to(discrete)
    assert choose(alias) == discrete
    rejected(other)
    rejected(root / 'missing')
    print("PASS synthetic AMD selection, override, device aliases and invalid devices")
