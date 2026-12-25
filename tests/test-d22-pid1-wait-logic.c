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
    puts("PASS: exact branch, wrapper exclusion, exact entry/return, target/thread/event/state agreement and later-return rejection");
}
