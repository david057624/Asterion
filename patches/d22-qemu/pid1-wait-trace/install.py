#!/usr/bin/env python3
"""Install diagnostic only in a disposable pinned QEMU source directory."""
from pathlib import Path
import argparse, subprocess

p = argparse.ArgumentParser()
p.add_argument("source", type=Path)
a = p.parse_args()
root = a.source.resolve()
this = Path(__file__).resolve().parent
if subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip() != "4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1":
    raise SystemExit("refuse unpinned QEMU source")
def splice(path, marker, replacement):
    src = root/path
    s = src.read_text()
    if s.count(marker) != 1 or replacement in s:
        raise SystemExit("missing/ambiguous/already-applied anchor: "+path)
    src.write_text(s.replace(marker,replacement,1))
for src,name in (("wait-logic.h","d22-wait-logic.h"),("d22-wait-trace.h","d22-wait-trace.h")):
    dst = root/"include/hw/arm"/name
    if dst.exists():
        raise SystemExit("refuse overwrite: "+str(dst))
    dst.write_bytes((this/src).read_bytes())
splice("target/arm/helper.h",'#ifdef TARGET_AARCH64\n#include "helper-a64.h"',
       '#ifndef CONFIG_USER_ONLY\nDEF_HELPER_4(d22_wait_trace, void, env, i64, i64, i32)\n#endif\n\n#ifdef TARGET_AARCH64\n#include "helper-a64.h"')
op = root/"target/arm/op_helper.c"
if "d22_wait_trace_enabled" in op.read_text():
    raise SystemExit("already installed")
op.write_text(op.read_text()+(this/"wait-runtime.c.fragment").read_text())
splice("target/arm/translate-a64.c",'#include "qemu/atomic128.h"',
       '#include "qemu/atomic128.h"\n#ifndef CONFIG_USER_ONLY\n#include "hw/arm/d22-wait-trace.h"\n#endif')
# Restrict insertion to target function because switch anchor recurs elsewhere.
src = root/"target/arm/translate-a64.c"
s = src.read_text()
mark = "static void aarch64_tr_translate_insn("
if s.count(mark) != 1:
    raise SystemExit("ambiguous translator function")
start = s.index(mark)
anchor = "    switch (extract32(insn, 25, 4)) {"
end = s.index("static void aarch64_tr_tb_stop",start)
if s[start:end].count(anchor) != 1:
    raise SystemExit("ambiguous decoder anchor")
hook = """#ifndef CONFIG_USER_ONLY
    if (unlikely(d22_wait_trace_enabled) && s->current_el == 1) {
        uint64_t target;
        enum D22WaitKind kind = d22_wait_classify(s->pc_curr, insn, &target);
        if (kind != D22_WAIT_NONE) {
            TCGv_i64 p = tcg_const_i64(s->pc_curr);
            TCGv_i64 t = tcg_const_i64(target);
            TCGv_i32 k = tcg_const_i32(kind);
            gen_helper_d22_wait_trace(cpu_env, p, t, k);
            tcg_temp_free_i64(p);
            tcg_temp_free_i64(t);
            tcg_temp_free_i32(k);
        }
    }
#endif
"""
src.write_text(s[:start]+s[start:end].replace(anchor,hook+anchor,1)+s[end:])
splice("hw/arm/t8015-idevice.c",'#include "hw/arm/d22-idevice.h"',
       '#include "hw/arm/d22-idevice.h"\n#ifdef CONFIG_TCG\n#include "hw/arm/d22-wait-trace.h"\n#endif')
# Place at machine init entry before any guest/device activity. Exact main
# version may reorder declarations; splice after opening state declaration only.
marker = "    D22IDeviceMachineState *s = D22_IDEVICE_MACHINE(machine);"
hook = """
    if (getenv("ASTERION_D22_PID1_WAIT_TRACE")) {
#ifdef CONFIG_TCG
        if (!d22_wait_trace_enable(s->kernelcache_fn, s->devicetree_fn,
                                   s->ramdisk_fn, s->trustcache_fn, s->nvram_fn,
                                   s->bootargs, machine->cpu_type,
                                   machine->ram_size, machine->smp.cpus,
                                   s->enable_ramfb,
                                   s->ans_discovery || s->usb_cold_discovery ||
                                   s->usb_gadget_qtest)) {
            exit(1);
        }
#else
        error_report("D22 PID1 wait trace requires TCG");
        exit(1);
#endif
    }
"""
splice("hw/arm/t8015-idevice.c",marker,marker+hook)

ram_marker = "    memory_region_add_subregion(sysmem, s->bootinfo.loader_start, sysram);"
splice("hw/arm/t8015-idevice.c", ram_marker, ram_marker+"""
#ifdef CONFIG_TCG
    d22_wait_trace_set_ram(sysram, s->bootinfo.loader_start);
#endif
""")
