#!/usr/bin/env python3
"""Install the isolated host-only T8015 storage probe into pinned QEMU."""
from pathlib import Path
import shutil
import sys

def replace_once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("D22 storage expected one source anchor: " + old[:120])
    return text.replace(old, new, 1)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-storage-qtest.py QEMU_SOURCE")
    root = Path(sys.argv[1])
    here = Path(__file__).resolve().parent
    machine_path = root / "hw/arm/t8015-idevice.c"
    meson_path = root / "hw/arm/meson.build"
    machine = machine_path.read_text()
    meson = meson_path.read_text()
    # Verify and stage all source anchors before changing disposable sources.
    include = '#include "hw/arm/xnudt.h"'
    machine = replace_once(machine, include, include +
                           '\n#include "hw/arm/apple-t8015-storage-probe.h"')
    pre = ('    XNUDTNode *node = arm_get_xnu_devicetree_node_by_path(devicetree, '
           '"/device-tree/arm-io");\n    assert(node != NULL);')
    machine = replace_once(machine, pre, pre + """
    T8015StorageProbeLayout storage_layout;
    if (!apple_t8015_storage_qtest_prepare(node, &storage_layout, &error_fatal)) {
        exit(1);
    }
""")
    # The loader's ANS/SART hiding stays intact. Only the pre-loader layout
    # snapshot is used, and all normal board MMIO is mapped at this point.
    post = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = replace_once(machine, post, """
    if (!apple_t8015_storage_qtest_create(OBJECT(machine), &storage_layout,
                                          sysram, s->bootinfo.loader_start,
                                          DEVICE(s->peripherals.aic), &error_fatal)) {
        exit(1);
    }
""" + post)
    registration = "arm_ss.add(files('t8015-idevice.c'), fdt)"
    meson = replace_once(meson, registration, registration +
                         "\narm_ss.add(files('t8015-storage-core.c', "
                         "'apple-t8015-storage-probe.c'))")
    for name in ("t8015-storage-core.c", "t8015-storage-core.h",
                 "apple-t8015-storage-probe.c"):
        shutil.copyfile(here / name, root / "hw/arm" / name)
    shutil.copyfile(here / "apple-t8015-storage-probe.h",
                    root / "include/hw/arm/apple-t8015-storage-probe.h")
    machine_path.write_text(machine)
    meson_path.write_text(meson)

if __name__ == "__main__":
    main()
