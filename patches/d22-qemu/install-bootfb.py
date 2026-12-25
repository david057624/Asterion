#!/usr/bin/env python3
"""Install only opt-in D22 boot scanout into the disposable pinned QEMU checkout.
Run after the existing repository build-script edits, before configure.
"""
from pathlib import Path
import sys

def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("D22 bootfb expected one source anchor: " + old[:120])
    return text.replace(old, new, 1)

def apply(root, fragment):
    xp, mp = root / "hw/arm/xnu.c", root / "hw/arm/t8015-idevice.c"
    xnu, machine = xp.read_text(), mp.read_text()
    if "D22_BOOTFB: " in xnu:
        raise SystemExit("D22 bootfb already applied")
    xnu = once(xnu, '#include "hw/arm/d22-idevice.h"',
               '#include "hw/arm/d22-idevice.h"\n#include "qemu/bswap.h"\n#include "exec/cpu-common.h"\n#include "ui/console.h"')
    xnu = once(xnu, "static size_t arm_load_xnu_bootargs(",
               fragment + "\nstatic size_t arm_load_xnu_bootargs(")
    xnu = once(xnu, "    gchar *dt_data = NULL;\n    uint64_t dtb_va = ptov_static(phys_ptr);",
               """    uint64_t bootfb_pa = 0;
    if (d22->enable_ramfb) {
        bootfb_pa = phys_ptr;
        if (!d22_bootfb_reserve(d22, devicetree, &phys_ptr,
                               info->loader_start, info->ram_size)) {
            return -1;
        }
    }

    gchar *dt_data = NULL;
    uint64_t dtb_va = ptov_static(phys_ptr);""")
    # Check reservation plus space for serialized DT/args and the existing
    # loader's 4MB padding before publishing boot args.
    xnu = once(xnu, "    arm_load_xnu_bootargs(info,",
               """    if (d22->enable_ramfb &&
        (phys_ptr > info->loader_start + info->ram_size ||
         sizeof(d22->boot_args) + UINT64_C(0xffff) >
             info->loader_start + info->ram_size - phys_ptr)) {
        error_report("D22 boot framebuffer leaves insufficient RAM for handoff");
        return -1;
    }
    arm_load_xnu_bootargs(info,""")
    xnu = once(xnu, "    phys_base += (sizeof(struct xnu_boot_args) + 0xffffull) & ~0xffffull;",
               """    if (d22->enable_ramfb && !d22_bootfb_create(bootfb_pa)) {
        return -1;
    }
    phys_base += (sizeof(struct xnu_boot_args) + 0xffffull) & ~0xffffull;""")
    # Fix existing option's broken 'off' behavior; false remains default.
    machine = once(machine, '''    if (strcmp(value, "on") == 0) {
        s->enable_ramfb = 1;
    } else if (strcmp(value, "off") != 0) {
        s->enable_ramfb = 0;
    }''','''    if (strcmp(value, "on") == 0) {
        s->enable_ramfb = 1;
    } else if (strcmp(value, "off") == 0) {
        s->enable_ramfb = 0;
    } else {
        error_setg(errp, "D22 ramfb must be on or off");
    }''')
    xp.write_text(xnu)
    mp.write_text(machine)

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-bootfb.py DISPOSABLE_QEMU_ROOT")
    apply(Path(sys.argv[1]), Path(__file__).with_name("bootfb.c.fragment").read_text())

