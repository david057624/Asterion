#!/usr/bin/env python3
"""Install a synthetic QTest-only caller-key AES fixture in pinned D22 QEMU."""
from pathlib import Path
import subprocess
import sys

def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("AES caller-key fixture expected one anchor: " + old[:120])
    return text.replace(old, new, 1)

def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-aes-caller-key-qtest.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    if subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip() != "4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1":
        raise SystemExit("refuse unpinned QEMU source")
    paths = ("hw/arm/t8015-idevice.c", "include/hw/arm/d22-idevice.h", "hw/arm/meson.build")
    machine, header, meson = ((root/p).read_text() for p in paths)
    a = '#include "hw/arm/apple-t8015-aes-cold-discovery.h"'
    machine = once(machine, a, a+'\n#include "hw/arm/apple-t8015-aes-caller-key-probe.h"')
    a = "    if (s->aes_cold_discovery && (s->ans_discovery ||"
    machine = once(machine, a, """    if (s->aes_caller_key_qtest && (s->aes_cold_discovery || s->ans_discovery ||
                                   s->usb_cold_discovery || s->usb_gadget_qtest ||
                                   getenv("ASTERION_D22_PID1_WAIT_TRACE"))) {
        error_setg(&error_fatal, "ASTERION_D22_AES_CALLER_KEY_QTEST_REQUIRED: diagnostic modes are mutually exclusive");
        exit(1);
    }
"""+a)
    a = "    if (!apple_t8015_aes_cold_prepare(s->aes_cold_discovery, devicetree,"
    machine = once(machine, a, """    if (!apple_t8015_aes_caller_key_qtest_prepare(s->aes_caller_key_qtest,
                                                  devicetree, &error_fatal)) {
        exit(1);
    }
"""+a)
    a = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, a, """    if (!apple_t8015_aes_caller_key_qtest_create(s->aes_caller_key_qtest,
                                                 OBJECT(machine), sysram,
                                                 s->bootinfo.loader_start,
                                                 &error_fatal)) {
        exit(1);
    }
"""+a)
    a = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, a, """static bool d22_get_aes_caller_key_qtest(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->aes_caller_key_qtest;
}
static void d22_set_aes_caller_key_qtest(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "AES caller-key QTest property is startup-only");
        return;
    }
    s->aes_caller_key_qtest = value;
}

"""+a+"""
    object_property_add_bool(obj, "aes-caller-key-qtest", d22_get_aes_caller_key_qtest,
                             d22_set_aes_caller_key_qtest);
    object_property_set_description(obj, "aes-caller-key-qtest",
        "Synthetic caller-key AES test only; no stock guest or hardware key service");
""")
    header = once(header, "    bool aes_cold_discovery;", "    bool aes_cold_discovery;\n    bool aes_caller_key_qtest;")
    a = "arm_ss.add(files('apple-t8015-aes-cold-discovery.c'))"
    meson = once(meson, a, a+"\narm_ss.add(files('apple-t8015-aes-caller-key-probe.c'))")
    copies = {"hw/arm/apple-t8015-aes-caller-key-probe.c": (here/"apple-t8015-aes-caller-key-probe.c").read_bytes(),
              "include/hw/arm/apple-t8015-aes-caller-key-probe.h": (here/"apple-t8015-aes-caller-key-probe.h").read_bytes()}
    if any((root/p).exists() for p in copies):
        raise SystemExit("AES caller-key fixture already installed")
    for path,data in zip(paths,(machine,header,meson)):
        (root/path).write_text(data)
    for path,data in copies.items():
        (root/path).write_bytes(data)

if __name__=="__main__":
    main()
