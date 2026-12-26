#!/usr/bin/env python3
"""Install explicit virtual ordinary AES policy after existing QTest overlays."""
from pathlib import Path
import subprocess
import sys


def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("AES virtual policy expected one anchor: " + old[:120])
    return text.replace(old, new, 1)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-aes-virtual-ordinary.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    if subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() != "4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1":
        raise SystemExit("refuse unpinned QEMU source")
    paths = ("hw/arm/t8015-idevice.c", "include/hw/arm/d22-idevice.h",
             "hw/arm/xnu.c", "hw/arm/meson.build")
    machine, header, xnu, meson = ((root / p).read_text() for p in paths)
    a = '#include "hw/arm/apple-t8015-gpio-probe.h"'
    machine = once(machine, a, a + '\n#include "hw/arm/apple-t8015-aes-virtual-policy.h"')
    if '#include "sysemu/qtest.h"' not in machine:
        machine = once(machine, a, a + '\n#include "sysemu/qtest.h"')
    a = "    if (s->gpio_qtest && (s->aes_caller_key_qtest ||"
    machine = once(machine, a, """    if (s->aes_virtual_ordinary && (s->gpio_qtest || s->aes_caller_key_qtest ||
                                   s->aes_cold_discovery || s->ans_discovery ||
                                   s->usb_cold_discovery || s->usb_gadget_qtest ||
                                   getenv("ASTERION_D22_PID1_WAIT_TRACE"))) {
        error_setg(&error_fatal, "ASTERION_D22_AES_VIRTUAL_REJECTED: diagnostic modes are mutually exclusive");
        exit(1);
    }
""" + a)
    a = "    if (!apple_t8015_gpio_qtest_prepare(s->gpio_qtest, devicetree, &error_fatal)) {"
    machine = once(machine, a, """    if (!apple_t8015_aes_virtual_prepare(s->aes_virtual_ordinary, devicetree,
            s->kernelcache_fn, s->ramdisk_fn, s->trustcache_fn,
            s->nvram_fn, s->bootargs, &error_fatal)) {
        exit(1);
    }
    if (s->aes_virtual_ordinary && !qtest_enabled() &&
        (s->enable_ramfb || !machine->cpu_type ||
         strcmp(machine->cpu_type, ARM_CPU_TYPE_NAME("apple-mistral")) ||
         machine->ram_size != UINT64_C(3221225472) || machine->smp.cpus != 6)) {
        error_setg(&error_fatal, "ASTERION_D22_AES_VIRTUAL_REJECTED: exact stock single-TCG machine context required");
        exit(1);
    }
""" + a)
    a = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, a, """    if (!apple_t8015_aes_virtual_create(s->aes_virtual_ordinary, OBJECT(machine),
            sysram, s->bootinfo.loader_start, DEVICE(s->peripherals.aic),
            &error_fatal) ||
        !apple_t8015_aes_virtual_create_security(s->aes_virtual_ordinary,
                                                OBJECT(machine), &error_fatal)) {
        exit(1);
    }
""" + a)
    a = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, a, """static bool d22_get_aes_virtual_ordinary(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->aes_virtual_ordinary;
}
static void d22_set_aes_virtual_ordinary(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "AES virtual ordinary property is startup-only");
        return;
    }
    s->aes_virtual_ordinary = value;
}

""" + a + """
    object_property_add_bool(obj, "aes-virtual-ordinary", d22_get_aes_virtual_ordinary,
                             d22_set_aes_virtual_ordinary);
    object_property_set_description(obj, "aes-virtual-ordinary",
        "Opt-in virtual ordinary AES only; all protected key classes unavailable");
""")
    a = "    bool gpio_qtest;"
    header = once(header, a, a + "\n    bool aes_virtual_ordinary;")
    a = '#include "hw/arm/apple-t8015-aes-cold-discovery.h"'
    xnu = once(xnu, a, a + '\n#include "hw/arm/apple-t8015-aes-virtual-policy.h"')
    xnu = once(xnu, "                !apple_t8015_aes_cold_keep(child)) {",
               "                !apple_t8015_aes_cold_keep(child) &&\n                !apple_t8015_aes_virtual_keep(child)) {")
    a = "arm_ss.add(files('t8015-gpio-core.c', 'apple-t8015-gpio-probe.c'))"
    meson = once(meson, a, a + "\narm_ss.add(files('apple-t8015-aes-virtual-policy.c'))")
    copies = {"hw/arm/apple-t8015-aes-virtual-policy.c": (here / "apple-t8015-aes-virtual-policy.c").read_bytes(),
              "include/hw/arm/apple-t8015-aes-virtual-policy.h": (here / "apple-t8015-aes-virtual-policy.h").read_bytes()}
    if any((root / name).exists() for name in copies):
        raise SystemExit("AES virtual ordinary policy already installed")
    for name, data in zip(paths, (machine, header, xnu, meson)):
        (root / name).write_text(data)
    for name, data in copies.items():
        (root / name).write_bytes(data)


if __name__ == "__main__":
    main()
