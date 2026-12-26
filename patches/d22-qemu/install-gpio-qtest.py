#!/usr/bin/env python3
"""Install original AP GPIO QTest-only fixture in pinned D22 QEMU."""
from pathlib import Path
import subprocess
import sys


def once(text, old, new):
    if text.count(old) != 1:
        raise SystemExit("GPIO QTest fixture expected one anchor: " + old[:120])
    return text.replace(old, new, 1)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: install-gpio-qtest.py QEMU_SOURCE")
    root, here = Path(sys.argv[1]), Path(__file__).resolve().parent
    if subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip() != "4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1":
        raise SystemExit("refuse unpinned QEMU source")
    paths = ("hw/arm/t8015-idevice.c", "include/hw/arm/d22-idevice.h", "hw/arm/meson.build")
    machine, header, meson = ((root / p).read_text() for p in paths)
    a = '#include "hw/arm/apple-t8015-aes-caller-key-probe.h"'
    machine = once(machine, a, a + '\n#include "hw/arm/apple-t8015-gpio-probe.h"')
    a = "    if (s->aes_caller_key_qtest && (s->aes_cold_discovery ||"
    machine = once(machine, a, """    if (s->gpio_qtest && (s->aes_caller_key_qtest || s->aes_cold_discovery ||
                          s->ans_discovery || s->usb_cold_discovery ||
                          s->usb_gadget_qtest || getenv("ASTERION_D22_PID1_WAIT_TRACE"))) {
        error_setg(&error_fatal, "ASTERION_D22_GPIO_QTEST_REJECTED: diagnostic modes are mutually exclusive");
        exit(1);
    }
""" + a)
    a = "    if (!apple_t8015_aes_caller_key_qtest_prepare(s->aes_caller_key_qtest,"
    machine = once(machine, a, """    if (!apple_t8015_gpio_qtest_prepare(s->gpio_qtest, devicetree, &error_fatal)) {
        exit(1);
    }
""" + a)
    a = "    qemu_register_reset(d22_cpu_reset, s);"
    machine = once(machine, a, """    if (!apple_t8015_gpio_qtest_create(s->gpio_qtest, OBJECT(machine),
                                       DEVICE(s->peripherals.aic), &error_fatal)) {
        exit(1);
    }
""" + a)
    a = "static void d22_instance_init(Object *obj) {"
    machine = once(machine, a, """static bool d22_get_gpio_qtest(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->gpio_qtest;
}
static void d22_set_gpio_qtest(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "GPIO QTest property is startup-only");
        return;
    }
    s->gpio_qtest = value;
}

""" + a + """
    object_property_add_bool(obj, "gpio-qtest", d22_get_gpio_qtest,
                             d22_set_gpio_qtest);
    object_property_set_description(obj, "gpio-qtest",
        "Synthetic AP GPIO digital fixture only; requires QTest, no guest");
""")
    header = once(header, "    bool aes_caller_key_qtest;", "    bool aes_caller_key_qtest;\n    bool gpio_qtest;")
    a = "arm_ss.add(files('apple-t8015-aes-caller-key-probe.c'))"
    meson = once(meson, a, a + "\narm_ss.add(files('t8015-gpio-core.c', 'apple-t8015-gpio-probe.c'))")
    copies = {f"hw/arm/{name}": (here / name).read_bytes() for name in (
        "t8015-gpio-core.c", "t8015-gpio-core.h", "apple-t8015-gpio-probe.c")}
    copies["include/hw/arm/apple-t8015-gpio-probe.h"] = (here / "apple-t8015-gpio-probe.h").read_bytes()
    if any((root / name).exists() for name in copies):
        raise SystemExit("GPIO QTest fixture already installed")
    for name, data in zip(paths, (machine, header, meson)):
        (root / name).write_text(data)
    for name, data in copies.items():
        (root / name).write_bytes(data)


if __name__ == "__main__":
    main()
