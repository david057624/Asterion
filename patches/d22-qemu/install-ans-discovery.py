#!/usr/bin/env python3
"""Install explicit cold ANS diagnostic observer after existing D22 patches."""
from pathlib import Path
import sys

def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("ANS discovery requires unique source anchor: " + old[:120])
    return text.replace(old, new, 1)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-ans-discovery.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    files = {p: (root / p).read_text() for p in (
        "hw/arm/t8015-idevice.c", "include/hw/arm/d22-idevice.h",
        "hw/arm/xnu.c", "hw/arm/meson.build", "hw/misc/apple-pmgr.c",
        "include/hw/misc/apple-pmgr.h")}
    machine = files["hw/arm/t8015-idevice.c"]
    anchor = '#include "hw/arm/apple-t8015-storage-probe.h"'
    machine = once(machine, anchor, anchor +
                   '\n#include "hw/arm/apple-t8015-ans-discovery.h"')
    anchor = "    T8015StorageProbeLayout storage_layout;"
    machine = once(machine, anchor, """    if (!apple_t8015_ans_discovery_prepare(s->ans_discovery, devicetree,
            s->kernelcache_fn, s->ramdisk_fn, s->trustcache_fn,
            s->nvram_fn, s->bootargs, &error_fatal)) {
        exit(1);
    }
""" + anchor)
    anchor = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, anchor, """    if (!apple_t8015_ans_discovery_create(OBJECT(machine), &error_fatal)) {
        exit(1);
    }
""" + anchor)
    anchor = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, anchor, """static bool d22_get_ans_discovery(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->ans_discovery;
}
static void d22_set_ans_discovery(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "ANS discovery is a startup-only diagnostic property");
        return;
    }
    s->ans_discovery = value;
}

""" + anchor + """
    object_property_add_bool(obj, "ans-discovery", d22_get_ans_discovery,
                             d22_set_ans_discovery);
    object_property_set_description(obj, "ans-discovery",
        "Cold ANS discovery trace only; requires stock 20F66 restore inputs");
""")
    files["hw/arm/t8015-idevice.c"] = machine
    header = files["include/hw/arm/d22-idevice.h"]
    anchor = "    int enable_ramfb;"
    files["include/hw/arm/d22-idevice.h"] = once(header, anchor,
                                                          anchor + "\n    bool ans_discovery;")
    xnu = files["hw/arm/xnu.c"]
    anchor = '#include "hw/arm/xnu.h"'
    xnu = once(xnu, anchor, anchor + '\n#include "hw/arm/apple-t8015-ans-discovery.h"')
    anchor = "            if (!keep_compatible((const char *)name->value)) {"
    # Only the two exact prevalidated node objects escape the filter in
    # diagnostic mode. Normal compatibility and security properties unchanged.
    xnu = once(xnu, anchor, """            if (!keep_compatible((const char *)name->value) &&
                !apple_t8015_ans_discovery_keep(child)) {""")
    files["hw/arm/xnu.c"] = xnu
    meson = files["hw/arm/meson.build"]
    anchor = "arm_ss.add(files('t8015-storage-core.c', 'apple-t8015-storage-probe.c'))"
    files["hw/arm/meson.build"] = once(meson, anchor, anchor +
        "\narm_ss.add(files('t8015-ans-discovery-core.c', 'apple-t8015-ans-discovery.c'))")
    pmgr = files["hw/misc/apple-pmgr.c"]
    anchor = "    MemoryRegion iomem;"
    pmgr = once(pmgr, anchor, anchor + "\n    hwaddr physical;")
    anchor = "    s->size = size;"
    pmgr = once(pmgr, anchor, anchor + "\n    s->physical = physical;")
    anchor = "static uint32_t apple_pmgr_read_reg(ApplePMGRState *s, hwaddr offset)"
    pmgr = once(pmgr, anchor, """static void (*ans_observer)(uint64_t, unsigned, bool, uint32_t);
void apple_pmgr_set_ans_observer(void (*callback)(uint64_t, unsigned, bool, uint32_t))
{
    ans_observer = callback;
}
static void observe_ans_gate(ApplePMGRState *s, hwaddr offset, unsigned size,
                            bool write, uint32_t value)
{
    if (ans_observer && s->physical == UINT64_C(0x232000000) &&
        offset == UINT64_C(0x80328) && size == 4) {
        ans_observer(s->physical + offset, size, write, value);
    }
}

""" + anchor)
    anchor = "    return apple_pmgr_read_reg(s, offset);"
    pmgr = once(pmgr, anchor, """    uint32_t value = apple_pmgr_read_reg(s, offset);
    observe_ans_gate(s, offset, size, false, value);
    return value;""")
    anchor = "    index = offset >> 2;\n    if (s->power_state_register[index]) {"
    pmgr = once(pmgr, anchor,
        "    observe_ans_gate(s, offset, size, true, value);\n" + anchor)
    files["hw/misc/apple-pmgr.c"] = pmgr
    header = files["include/hw/misc/apple-pmgr.h"]
    anchor = "DeviceState *apple_pmgr_create(XNUDTNode *arm_io, XNUDTNode *node);"
    files["include/hw/misc/apple-pmgr.h"] = once(header, anchor, anchor +
        "\nvoid apple_pmgr_set_ans_observer(void (*callback)(uint64_t, unsigned, bool, uint32_t));")
    copies = {f"hw/arm/{p}": (here / p).read_bytes() for p in (
        "t8015-ans-discovery-core.c", "t8015-ans-discovery-core.h",
        "apple-t8015-ans-discovery.c")}
    copies["include/hw/arm/apple-t8015-ans-discovery.h"] = (
        here / "apple-t8015-ans-discovery.h").read_bytes()
    for p in copies:
        if (root / p).exists():
            raise SystemExit("ANS discovery already installed or file collision: " + p)
    # Validate all anchors plus copy source files before disposable-tree writes.
    for p, content in files.items():
        (root / p).write_text(content)
    for p, content in copies.items():
        (root / p).write_bytes(content)

if __name__ == "__main__":
    main()
