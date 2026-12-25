#!/usr/bin/env python3
"""Optional authentic XNU boot-console mode for disposable pinned D22 QEMU.

Run AFTER existing install-bootfb.py, before configure. 'off' default and
'on' graphical/Windows preview retain exact existing handoff. 'text' only
selects XNU's own boot Video text flag, never paints host pixels/logos.
"""
from pathlib import Path
import sys

def once(text,old,new):
    if text.count(old)!=1:raise SystemExit("D22 text console expected unique source anchor: "+old[:100])
    return text.replace(old,new,1)

def apply(root):
    hp=root/"include/hw/arm/d22-idevice.h"
    xp=root/"hw/arm/xnu.c";mp=root/"hw/arm/t8015-idevice.c"
    h=hp.read_text();x=xp.read_text();m=mp.read_text()
    if "D22_BOOTFB_TEXT" in x:raise SystemExit("already applied")
    h=once(h,"    int enable_ramfb;","    int enable_ramfb;\n    bool bootfb_text;")
    m=once(m,'return strdup(s->enable_ramfb ? "on" : "off");',
              'return strdup(s->enable_ramfb ? (s->bootfb_text ? "text" : "on") : "off");')
    m=once(m,'''    if (strcmp(value, "on") == 0) {
        s->enable_ramfb = 1;
    } else if (strcmp(value, "off") == 0) {
        s->enable_ramfb = 0;
    } else {
        error_setg(errp, "D22 ramfb must be on or off");
    }''','''    if (strcmp(value, "on") == 0 || strcmp(value, "text") == 0) {
        s->enable_ramfb = 1;
        s->bootfb_text = strcmp(value, "text") == 0;
    } else if (strcmp(value, "off") == 0) {
        s->enable_ramfb = 0;
        s->bootfb_text = false;
    } else {
        error_setg(errp, "D22 ramfb must be on, off, or text");
    }''')
    x=once(x,"    d22->boot_args.Video.v_display = 1;",
              '''    /* D22_BOOTFB_TEXT: XNU PE_create_console chooses kPETextMode for
     * zero v_display, graphics mode otherwise. Only explicit diagnostic
     * ramfb=text selects this. It does not alter guest serial bootargs,
     * security policy, native CLCD or Windows preview semantics. */
    d22->boot_args.Video.v_display = d22->bootfb_text ? 0 : 1;''')
    hp.write_text(h);xp.write_text(x);mp.write_text(m)

if __name__=="__main__":
    if len(sys.argv)!=2:raise SystemExit("usage: install-bootfb-text.py DISPOSABLE_QEMU_ROOT")
    apply(Path(sys.argv[1]))
