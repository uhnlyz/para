.section .rsrc,"dr"
base:
root:
.long 0,0
.short 0,0,0,2
.long 3, icons-base + 0x80000000
.long 14, groups-base + 0x80000000
icons:
.long 0,0
.short 0,0,0,7
.long 1, iconlang0-base + 0x80000000
.long 2, iconlang1-base + 0x80000000
.long 3, iconlang2-base + 0x80000000
.long 4, iconlang3-base + 0x80000000
.long 5, iconlang4-base + 0x80000000
.long 6, iconlang5-base + 0x80000000
.long 7, iconlang6-base + 0x80000000
groups:
.long 0,0
.short 0,0,0,1
.long 1, grouplang-base + 0x80000000
iconlang0:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry0-base
iconlang1:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry1-base
iconlang2:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry2-base
iconlang3:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry3-base
iconlang4:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry4-base
iconlang5:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry5-base
iconlang6:
.long 0,0
.short 0,0,0,1
.long 1033, iconentry6-base
grouplang:
.long 0,0
.short 0,0,0,1
.long 1033, groupentry-base
iconentry0:
.rva icondata0
.long 618,0,0
iconentry1:
.rva icondata1
.long 931,0,0
iconentry2:
.rva icondata2
.long 1187,0,0
iconentry3:
.rva icondata3
.long 1578,0,0
iconentry4:
.rva icondata4
.long 2075,0,0
iconentry5:
.rva icondata5
.long 4131,0,0
iconentry6:
.rva icondata6
.long 8152,0,0
groupentry:
.rva groupdata
.long 104,0,0
.balign 4
icondata0:
.incbin "icon0.bin"
.balign 4
icondata1:
.incbin "icon1.bin"
.balign 4
icondata2:
.incbin "icon2.bin"
.balign 4
icondata3:
.incbin "icon3.bin"
.balign 4
icondata4:
.incbin "icon4.bin"
.balign 4
icondata5:
.incbin "icon5.bin"
.balign 4
icondata6:
.incbin "icon6.bin"
.balign 4
groupdata:
.incbin "group.bin"
