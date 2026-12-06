# Go's internal PE linker does not resolve resource symbol offsets in this COFF object.
# Restore the image-relative resource offsets and verify each payload against the ICO.
import pathlib,struct,subprocess,re
exe=pathlib.Path('../mirea-planner/Para.exe'); data=bytearray(exe.read_bytes())
pe=struct.unpack_from('<I',data,0x3c)[0]; count=struct.unpack_from('<H',data,pe+6)[0]; optsz=struct.unpack_from('<H',data,pe+20)[0]
for i in range(count):
 h=pe+24+optsz+40*i
 if data[h:h+8].rstrip(b'\0')==b'.rsrc':
  _,rva,rawsize,raw=struct.unpack_from('<IIII',data,h+8);break
else:raise RuntimeError('No resource section')
sym={m.group(2):int(m.group(1),16) for m in re.finditer(r'0x([0-9a-f]+) (iconentry\d+|icondata\d+|groupentry|groupdata)\s*$',subprocess.check_output(['objdump','-t','icon_windows_amd64.syso'],text=True),re.M)}
ico=pathlib.Path('../mirea-planner/Para.ico').read_bytes(); n=struct.unpack_from('<H',ico,4)[0]
for i in range(n):
 size,offset=struct.unpack_from('<II',ico,6+i*16+8); entry=sym[f'iconentry{i}']; target=sym[f'icondata{i}']; assert data[raw+target:raw+target+size]==ico[offset:offset+size];struct.pack_into('<I',data,raw+entry,rva+target)
struct.pack_into('<I',data,raw+sym['groupentry'],rva+sym['groupdata']);exe.write_bytes(data)
print(f'Validated {n} icon images in PE resources.')
