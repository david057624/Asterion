#!/usr/bin/env python3
"""Install explicit closed-by-default stock AES first-access observer."""
from pathlib import Path
import subprocess
import sys

def once(s, a, b):
    if s.count(a) != 1:
        raise SystemExit("AES cold observer missing unique anchor: " + a[:120])
    return s.replace(a, b, 1)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-aes-cold-discovery.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    if subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"],text=True).strip() != "4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1":
        raise SystemExit("refuse unpinned QEMU source")
    paths = ("hw/arm/t8015-idevice.c", "include/hw/arm/d22-idevice.h", "hw/arm/xnu.c", "hw/arm/meson.build")
    machine, header, xnu, meson = ((root/p).read_text() for p in paths)
    a = '#include "hw/arm/apple-t8015-usb-cold-discovery.h"'
    machine = once(machine, a, a+'\n#include "hw/arm/apple-t8015-aes-cold-discovery.h"')
    a = '    if (getenv("ASTERION_D22_PID1_WAIT_TRACE")) {'
    machine = once(machine, a, """    if (s->aes_cold_discovery && (s->ans_discovery || s->usb_cold_discovery ||
                                 s->usb_gadget_qtest)) {
        error_setg(&error_fatal, "ASTERION_D22_AES_COLD_REJECTED: discovery and QTest profiles are mutually exclusive");
        exit(1);
    }
    if (s->aes_cold_discovery && getenv("ASTERION_D22_PID1_WAIT_TRACE")) {
        error_setg(&error_fatal, "ASTERION_D22_AES_COLD_REJECTED: PID1 wait tracing is mutually exclusive");
        exit(1);
    }
"""+a)
    a = '                                   s->usb_gadget_qtest)) {'
    machine = once(machine, a, '                                   s->usb_gadget_qtest || s->aes_cold_discovery)) {')
    a = "    if (s->usb_cold_discovery && (s->ans_discovery ||"
    machine = once(machine, a, """    if (!apple_t8015_aes_cold_prepare(s->aes_cold_discovery, devicetree,
            s->kernelcache_fn, s->ramdisk_fn, s->trustcache_fn,
            s->nvram_fn, s->bootargs, &error_fatal)) {
        exit(1);
    }
"""+a)
    a = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, a, """    if (!apple_t8015_aes_cold_create(OBJECT(machine), &error_fatal)) {
        exit(1);
    }
"""+a)
    a = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, a, """static bool d22_get_aes_cold_discovery(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->aes_cold_discovery;
}
static void d22_set_aes_cold_discovery(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "AES cold discovery is a startup-only diagnostic property");
        return;
    }
    s->aes_cold_discovery = value;
}

"""+a+"""
    object_property_add_bool(obj, "aes-cold-discovery", d22_get_aes_cold_discovery,
                             d22_set_aes_cold_discovery);
    object_property_set_description(obj, "aes-cold-discovery",
        "Stock restore AES first MMIO error only; no crypto, keys or DMA");
""")
    header = once(header, "    bool usb_cold_discovery;", "    bool usb_cold_discovery;\n    bool aes_cold_discovery;")
    a = '#include "hw/arm/apple-t8015-usb-cold-discovery.h"'
    xnu = once(xnu, a, a+'\n#include "hw/arm/apple-t8015-aes-cold-discovery.h"')
    xnu = once(xnu, "                !apple_t8015_usb_cold_keep(child)) {",
               "                !apple_t8015_usb_cold_keep(child) &&\n                !apple_t8015_aes_cold_keep(child)) {")
    a = "arm_ss.add(files('apple-t8015-usb-cold-discovery.c'))"
    meson = once(meson, a, a+"\narm_ss.add(files('apple-t8015-aes-cold-discovery.c'))")
    copies = {"hw/arm/apple-t8015-aes-cold-discovery.c": (here/"apple-t8015-aes-cold-discovery.c").read_bytes(),
              "include/hw/arm/apple-t8015-aes-cold-discovery.h": (here/"apple-t8015-aes-cold-discovery.h").read_bytes()}
    if any((root/p).exists() for p in copies):
        raise SystemExit("AES cold observer already installed")
    for path, data in zip(paths, (machine, header, xnu, meson)):
        (root/path).write_text(data)
    for path, data in copies.items():
        (root/path).write_bytes(data)

if __name__ == "__main__":
    main()
