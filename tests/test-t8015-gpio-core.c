/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "t8015-gpio-core.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static T8015GpioCore s;
static uint32_t pinreg(unsigned pin) { return pin * 4; }
static uint32_t status(unsigned g, unsigned pin) {
    return 0x800u + g * 0x40u + (pin / 32) * 4u;
}
static uint32_t bit(unsigned pin) { return UINT32_C(1) << (pin % 32); }
static uint32_t cfg(unsigned mode, unsigned group) {
    return (mode << 1) | (group << 16) | T8015_GPIO_INPUT_ENABLE;
}
static uint32_t rd(uint32_t off) {
    uint32_t value = 0;
    assert(t8015_gpio_read(&s, off, 4, &value));
    return value;
}
static void wr(uint32_t off, uint32_t v) {
    assert(t8015_gpio_write(&s, off, 4, v));
}
static void drive(unsigned pin, bool state) {
    assert(t8015_gpio_input(&s, pin, state));
}
static void ack(unsigned g, unsigned pin) { wr(status(g,pin), bit(pin)); }

static void reset_and_digital(void)
{
    unsigned p,g,w;
    t8015_gpio_reset(&s);
    for(p=0;p<T8015_GPIO_PINS;++p) assert(rd(pinreg(p))==14);
    for(g=0;g<T8015_GPIO_GROUPS;++g) {
        assert(!t8015_gpio_irq(&s,g));
        for(w=0;w<7;++w) assert(rd(0x800+g*0x40+w*4)==0);
    }
    wr(pinreg(131), 3); /* output high */
    assert(rd(pinreg(131))==3);
    drive(131,false);
    assert(rd(pinreg(131))==3);
    wr(pinreg(131),2); assert(rd(pinreg(131))==2);
    wr(pinreg(132), cfg(0,0)); /* input, explicit sample */
    drive(132,true); assert(rd(pinreg(132))==(cfg(0,0)|1));
    drive(132,false); assert(rd(pinreg(132))==cfg(0,0));
    wr(pinreg(132),(2u<<5)|3u); /* alternate mux storage, not real peripheral */
    drive(132,true); assert(rd(pinreg(132))==((2u<<5)|3u));
    assert(!t8015_gpio_irq(&s,0));
    puts("GPIO_CORE_SYNTHETIC_RESET_DIGITAL_PASS");
}
static void edges(void)
{
    t8015_gpio_reset(&s);
    wr(pinreg(131),cfg(4,1)); /* rising */
    drive(131,true); /* baseline does not invent an edge */
    assert(!t8015_gpio_irq(&s,1));
    drive(131,false); assert(!t8015_gpio_irq(&s,1));
    drive(131,true); assert(rd(status(1,131))==bit(131));
    assert(t8015_gpio_irq(&s,1)&&!t8015_gpio_irq(&s,0));
    assert(!t8015_gpio_write(&s,pinreg(131),4,cfg(4,2)));
    ack(1,131); assert(!t8015_gpio_irq(&s,1));
    wr(pinreg(131),cfg(5,2)); /* falling */
    drive(131,false); assert(rd(status(2,131))==bit(131));
    ack(2,131); drive(131,true); assert(!t8015_gpio_irq(&s,2));
    wr(pinreg(132),cfg(6,2));
    drive(132,false);drive(132,true);
    drive(131,false);
    assert(rd(status(2,132))==(bit(131)|bit(132)));
    ack(2,131); assert(rd(status(2,132))==bit(132));
    ack(2,132); drive(132,false); assert(rd(status(2,132))==bit(132));
    wr(pinreg(132),cfg(7,2)); /* no new edges, latched edge W1C */
    ack(2,132);drive(132,true);assert(!t8015_gpio_irq(&s,2));
    puts("GPIO_CORE_EDGES_GROUPS_W1C_PASS");
}
static void levels(void)
{
    t8015_gpio_reset(&s);
    wr(pinreg(222),cfg(2,6));
    assert(!t8015_gpio_irq(&s,6)); /* undriven */
    drive(222,true); assert(rd(status(6,222))==bit(222));
    ack(6,222); assert(t8015_gpio_irq(&s,6)); /* live fixture level */
    drive(222,false); assert(!t8015_gpio_irq(&s,6));
    wr(pinreg(222),cfg(3,6)); assert(t8015_gpio_irq(&s,6));
    drive(222,true); assert(!t8015_gpio_irq(&s,6));
    wr(pinreg(222),cfg(2,6)|(1u<<5)); /* alternate device not wired */
    assert(!t8015_gpio_irq(&s,6));
    wr(pinreg(222),(2u<<1)|(6u<<16)); /* input enable absent */
    assert(!t8015_gpio_irq(&s,6));
    puts("GPIO_CORE_LIVE_LEVEL_AND_LAST_PIN_PASS");
}
static void errors(void)
{
    T8015GpioCore before;
    uint32_t v=0x12345678;
    t8015_gpio_reset(&s);
    before=s;
    assert(!t8015_gpio_write(&s,0,1,0));
    assert(!t8015_gpio_write(&s,1,4,0));
    assert(!t8015_gpio_write(&s,pinreg(223),4,0));
    assert(!t8015_gpio_write(&s,0,4,1u<<21)); /* lock not implemented */
    assert(!t8015_gpio_write(&s,0,4,1u<<11)); /* electrical behavior unsupported */
    assert(!t8015_gpio_write(&s,0,4,7u<<16));
    assert(!t8015_gpio_write(&s,status(6,222),4,1u<<31));
    assert(!t8015_gpio_write(&s,0x81c,4,0)); /* hole in group bank */
    assert(!t8015_gpio_write(&s,0x9c0,4,0)); /* group7 invalid */
    assert(!t8015_gpio_read(&s,0x1000,4,&v)&&v==0x12345678);
    assert(!t8015_gpio_read(&s,2,4,&v));
    assert(!t8015_gpio_input(&s,223,true));
    assert(memcmp(&s,&before,sizeof(s))==0);
    puts("GPIO_CORE_FAIL_CLOSED_PASS");
}
int main(void)
{
    reset_and_digital(); edges(); levels(); errors();
    t8015_gpio_reset(&s); assert(rd(pinreg(222))==14&&!t8015_gpio_irq(&s,6));
    puts("GPIO_CORE_RESET_ISOLATION_PASS");
    return 0;
}
