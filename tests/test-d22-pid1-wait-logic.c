#include "wait-logic.h"
#include <assert.h>
#include <stdio.h>
static uint32_t bl(uint64_t pc,uint64_t t) { return 0x94000000 | (((t-pc)>>2)&0x03ffffff); }
int main(void)
{
    uint64_t t, pc=UINT64_C(0xfffffff00722f000), p=UINT64_C(0xfffffff123456780);
    assert(d22_wait_classify(pc,bl(pc,D22_WAIT_BLOCK),&t)==D22_WAIT_CALL && t==D22_WAIT_BLOCK);
    assert(d22_wait_classify(D22_WAIT_ENTRY,0xd10143ff,&t)==D22_WAIT_ENTER);
    assert(d22_wait_classify(D22_WAIT_RET,0xd65f03c0,&t)==D22_WAIT_RETURN);
    assert(d22_wait_classify(D22_WAIT_RET,0xd503201f,&t)==D22_WAIT_NONE);
    assert(d22_wait_classify(0x40000000,bl(0x40000000,D22_WAIT_BLOCK),&t)==D22_WAIT_NONE);
    assert(d22_wait_classify(UINT64_C(0xfffffff007222de4),0x17ffee39,&t)==D22_WAIT_NONE);
    D22WaitRecord r[]={
        {.thread=p,.tid=344,.pc=pc,.target=D22_WAIT_BLOCK,.kind=D22_WAIT_CALL},
        {.thread=p+8,.tid=345,.kind=D22_WAIT_RETURN},
        {.thread=p,.tid=344,.event=0x1234,.pc=D22_WAIT_ENTRY,.kind=D22_WAIT_ENTER},
        {.thread=p,.tid=344,.pc=D22_WAIT_RET,.kind=D22_WAIT_RETURN},
    };
    assert(d22_wait_pending_call(r,3,2)==&r[0]);
    assert(!d22_wait_pending_call(r,4,2));
    assert(!d22_wait_pending_call(r+1,2,1));
    assert(d22_wait_final_match(&r[2],344,1,0x1234,0));
    assert(!d22_wait_final_match(&r[2],345,1,0x1234,0));
    assert(!d22_wait_final_match(&r[2],344,0,0x1234,0));
    assert(!d22_wait_final_match(&r[2],344,5,0x1234,0));
    assert(!d22_wait_final_match(&r[2],344,1,0x4321,0));
    assert(!d22_wait_final_match(&r[2],344,1,0x1234,0x42));
    /* Exact linked callers and wrapper PCs; arbitrary PLK code remains off. */
    assert(d22_wait_classify(D22_IMG4_GATE_CALL,0x940056fd,&t)==D22_WAIT_GATE_UPSTREAM && t==D22_IMG4_GATE_STUB);
    assert(d22_wait_classify(D22_APFS_GATE_CALL,0x9401a850,&t)==D22_WAIT_GATE_UPSTREAM && t==D22_APFS_GATE_STUB);
    assert(d22_wait_classify(D22_IMG4_GATE_CALL,0xd503201f,&t)==D22_WAIT_NONE);
    assert(d22_wait_classify(D22_APFS_GATE_CALL+4,0x9401a850,&t)==D22_WAIT_NONE);
    assert(d22_wait_classify(D22_GATE_MTX_CALL,0x97fffded,&t)==D22_WAIT_GATE_WRAPPER && t==D22_GATE_WAIT);
    assert(d22_wait_classify(D22_GATE_RW_CALL,0x94000016,&t)==D22_WAIT_GATE_WRAPPER && t==D22_GATE_WAIT);
    assert(d22_wait_classify(D22_GATE_RW_CALL,0xd503201f,&t)==D22_WAIT_NONE);
    D22WaitRecord chain[]={
        {.thread=p,.tid=344,.pc=D22_IMG4_GATE_CALL,.target=D22_IMG4_GATE_STUB,.kind=D22_WAIT_GATE_UPSTREAM},
        {.thread=p+8,.tid=345,.kind=D22_WAIT_RETURN},
        {.thread=p,.tid=344,.pc=D22_GATE_MTX_CALL,.target=D22_GATE_WAIT,.kind=D22_WAIT_GATE_WRAPPER},
        {.thread=p,.tid=344,.pc=D22_GATE_BLOCK_CALL,.target=D22_WAIT_ENTRY,.kind=D22_WAIT_CALL},
        {.thread=p,.tid=344,.event=0x1234,.pc=D22_WAIT_ENTRY,.kind=D22_WAIT_ENTER},
    };
    const D22WaitRecord *wrapper=NULL;
    assert(d22_wait_pending_call(chain,5,4)==&chain[3]);
    assert(d22_wait_gate_upstream(chain,5,3,&wrapper)==&chain[0] && wrapper==&chain[2]);
    /* mismatched subsystem/wrapper cannot inherit stale upstream record */
    chain[2].pc=D22_GATE_RW_CALL;
    assert(!d22_wait_gate_upstream(chain,5,3,&wrapper) && !wrapper);
    /* exact APFS pair */
    chain[0].pc=D22_APFS_GATE_CALL;chain[0].target=D22_APFS_GATE_STUB;
    assert(d22_wait_gate_upstream(chain,5,3,&wrapper)==&chain[0] && wrapper==&chain[2]);
    chain[0].target=D22_IMG4_GATE_STUB;
    assert(!d22_wait_gate_upstream(chain,5,3,&wrapper));
    chain[0].target=D22_APFS_GATE_STUB;chain[0].tid=347;
    assert(!d22_wait_gate_upstream(chain,5,3,&wrapper));
    chain[0].tid=344;chain[0].thread=p+8;
    assert(!d22_wait_gate_upstream(chain,5,3,&wrapper));
    chain[0].thread=p;
    chain[1].thread=p;chain[1].tid=344; /* intervening same-thread return */
    assert(!d22_wait_gate_upstream(chain,5,3,&wrapper));
    chain[1].thread=p+8;chain[1].tid=345;
    assert(!d22_wait_gate_upstream(chain+2,3,1,&wrapper)); /* no upstream */
    /* Existing matching block proof remains, even if upstream unverified. */
    assert(d22_wait_pending_call(chain+2,3,2)==&chain[3]);
    assert(d22_wait_final_match(&chain[4],344,1,0x1234,0));
    assert(!d22_wait_final_match(&chain[4],344,1,0x4321,0));
    puts("PASS: exact branch, wrapper exclusion, exact entry/return, target/thread/event/state agreement and later-return rejection");
    puts("PASS: exact AppleImage4-mtx and APFS-rw pairs; wrong instruction, wrong pair, thread/TID, stale intervening event and missing upstream rejected");
}
