#!/usr/bin/env python3
"""Install closed-by-default first-access USB observer after D22 overlays."""
from pathlib import Path
import sys

def once(s,a,b):
    if s.count(a)!=1:raise SystemExit("USB cold observer missing unique anchor: "+a[:120])
    return s.replace(a,b,1)

def main():
    if len(sys.argv)!=2:raise SystemExit("usage: install-usb-cold-discovery.py QEMU_SOURCE")
    root,here=Path(sys.argv[1]),Path(__file__).resolve().parent
    paths=("hw/arm/t8015-idevice.c","include/hw/arm/d22-idevice.h","hw/arm/xnu.c","hw/arm/meson.build")
    machine,header,xnu,meson=((root/p).read_text() for p in paths)
    a='#include "hw/arm/apple-t8015-ans-discovery.h"'
    machine=once(machine,a,a+'\n#include "hw/arm/apple-t8015-usb-cold-discovery.h"')
    a="    if (!apple_t8015_ans_discovery_prepare(s->ans_discovery, devicetree,"
    machine=once(machine,a,"""    if (s->usb_cold_discovery && (s->ans_discovery ||
        (object_property_find(OBJECT(machine), "usb-gadget-qtest") &&
         object_property_get_bool(OBJECT(machine), "usb-gadget-qtest", &error_abort)))) {
        error_setg(&error_fatal, "ASTERION_D22_USB_COLD_REJECTED: discovery and QTest profiles are mutually exclusive");
        exit(1);
    }
    if (!apple_t8015_usb_cold_prepare(s->usb_cold_discovery, devicetree,
            s->kernelcache_fn, s->ramdisk_fn, s->trustcache_fn,
            s->nvram_fn, s->bootargs, &error_fatal)) {
        exit(1);
    }
"""+a)
    a="    qemu_register_reset(d22_cpu_reset, s);"
    machine=once(machine,a,"""    if (!apple_t8015_usb_cold_create(OBJECT(machine), &error_fatal)) {
        exit(1);
    }
"""+a)
    a="static void d22_instance_init(Object *obj) {"
    machine=once(machine,a,"""static bool d22_get_usb_cold_discovery(Object *obj, Error **errp)
{
    (void)errp;
    return D22_IDEVICE_MACHINE(obj)->usb_cold_discovery;
}
static void d22_set_usb_cold_discovery(Object *obj, bool value, Error **errp)
{
    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(obj);
    if (s->devicetree != NULL) {
        error_setg(errp, "USB cold discovery is a startup-only diagnostic property");
        return;
    }
    s->usb_cold_discovery = value;
}

"""+a+"""
    object_property_add_bool(obj, "usb-cold-discovery", d22_get_usb_cold_discovery,
                             d22_set_usb_cold_discovery);
    object_property_set_description(obj, "usb-cold-discovery",
        "Stock restore cold USB first MMIO access only; no USB controller");
""")
    header=once(header,"    bool ans_discovery;","    bool ans_discovery;\n    bool usb_cold_discovery;")
    a='#include "hw/arm/apple-t8015-ans-discovery.h"'
    xnu=once(xnu,a,a+'\n#include "hw/arm/apple-t8015-usb-cold-discovery.h"')
    a="                !apple_t8015_ans_discovery_keep(child)) {"
    xnu=once(xnu,a,"                !apple_t8015_ans_discovery_keep(child) &&\n                !apple_t8015_usb_cold_keep(child)) {")
    a="arm_ss.add(files('t8015-ans-discovery-core.c', 'apple-t8015-ans-discovery.c'))"
    meson=once(meson,a,a+"\narm_ss.add(files('apple-t8015-usb-cold-discovery.c'))")
    copies={"hw/arm/apple-t8015-usb-cold-discovery.c":(here/"apple-t8015-usb-cold-discovery.c").read_bytes(),
            "include/hw/arm/apple-t8015-usb-cold-discovery.h":(here/"apple-t8015-usb-cold-discovery.h").read_bytes()}
    if any((root/p).exists() for p in copies):raise SystemExit("USB cold observer already installed")
    for path,data in zip(paths,(machine,header,xnu,meson)):(root/path).write_text(data)
    for path,data in copies.items():(root/path).write_bytes(data)

if __name__=="__main__":main()
