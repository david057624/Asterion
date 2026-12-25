#!/usr/bin/env python3
"""Install the closed-by-default D22 synthetic USB QTest adapter."""
from pathlib import Path
import sys

def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("USB gadget fixture expected unique source anchor: " + old[:120])
    return text.replace(old, new, 1)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-usb-gadget-qtest.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    machine_path = "hw/arm/t8015-idevice.c"
    header_path = "include/hw/arm/d22-idevice.h"
    meson_path = "hw/arm/meson.build"
    machine = (root / machine_path).read_text()
    header = (root / header_path).read_text()
    meson = (root / meson_path).read_text()
    anchor = '#include "hw/arm/apple-t8015-ans-discovery.h"'
    machine = once(machine, anchor, anchor + '\n#include "hw/arm/apple-t8015-usb-gadget-probe.h"')
    anchor = "    T8015StorageProbeLayout storage_layout;"
    machine = once(machine, anchor, """    T8015UsbGadgetProbeLayout usb_gadget_layout;
    if (!apple_t8015_usb_gadget_qtest_prepare(s->usb_gadget_qtest, node,
                                             &usb_gadget_layout, &error_fatal)) {
        exit(1);
    }
""" + anchor)
    anchor = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, anchor, """    if (!apple_t8015_usb_gadget_qtest_create(OBJECT(machine), &usb_gadget_layout,
                                              sysram, s->bootinfo.loader_start,
                                              DEVICE(s->peripherals.aic), &error_fatal)) {
        exit(1);
    }
""" + anchor)
    anchor = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, anchor, """static bool d22_get_usb_gadget_qtest(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->usb_gadget_qtest;
}
static void d22_set_usb_gadget_qtest(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "USB gadget QTest is a startup-only fixture property");
        return;
    }
    s->usb_gadget_qtest = value;
}

""" + anchor + """
    object_property_add_bool(obj, "usb-gadget-qtest", d22_get_usb_gadget_qtest,
                             d22_set_usb_gadget_qtest);
    object_property_set_description(obj, "usb-gadget-qtest",
        "Synthetic USB peripheral transport only; requires QTest accelerator");
""")
    anchor = "    bool ans_discovery;"
    header = once(header, anchor, anchor + "\n    bool usb_gadget_qtest;")
    anchor = "arm_ss.add(files('t8015-ans-discovery-core.c', 'apple-t8015-ans-discovery.c'))"
    meson = once(meson, anchor, anchor + "\narm_ss.add(files('t8015-usb-gadget-core.c', 'apple-t8015-usb-gadget-probe.c'))")
    copies = {f"hw/arm/{p}": (here / p).read_bytes() for p in (
        "t8015-usb-gadget-core.c", "t8015-usb-gadget-core.h", "apple-t8015-usb-gadget-probe.c")}
    copies["include/hw/arm/apple-t8015-usb-gadget-probe.h"] = (here / "apple-t8015-usb-gadget-probe.h").read_bytes()
    for p in copies:
        if (root / p).exists():
            raise SystemExit("USB gadget fixture already installed or file collision: " + p)
    # Verify all source anchors before modifying disposable QEMU.
    for p, content in ((machine_path, machine), (header_path, header), (meson_path, meson)):
        (root / p).write_text(content)
    for p, content in copies.items():
        (root / p).write_bytes(content)

if __name__ == "__main__":
    main()
