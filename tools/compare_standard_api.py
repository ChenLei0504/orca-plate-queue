"""Isolated C++ source probes; no networking DLL, account, or printer access.

Run against a pinned upstream checkout and the working queue bridge source.
MSVC is required on Windows. Generated binaries contain only extracted pure
parameter builders and file-open probes, with a fake Agent for address lookup.
No upstream dispatch, authentication, or network function is compiled.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess


def extract(source, signature):
    """Extract the actual C++ definition, ignoring braces in comments/strings."""
    start = source.index(signature)
    brace = source.index('{', start)
    depth, i, state = 0, brace, ''
    while i < len(source):
        ch, pair = source[i], source[i:i+2]
        if state in ('"', "'"):
            if ch == '\\': i += 2; continue
            if ch == state: state = ''
        elif state == '//':
            if ch == '\n': state = ''
        elif state == '/*':
            if pair == '*/': state = ''; i += 2; continue
        elif pair in ('//', '/*'):
            state = pair; i += 2; continue
        elif ch in ('"', "'"): state = ch
        elif ch == '{': depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0: return source[start:i+1]
        i += 1
    raise ValueError('Unclosed definition: '+signature)


def path_open_mode(queue, archive):
    sha = ' '.join(extract(queue, 'std::string sha256_file_hex(').split())
    zip_read = ' '.join(extract(archive, 'bool read_entry(').split())
    if 'out->file_path = path.as_string();' not in extract(queue, 'bool parse_command('):
        raise ValueError('Upstream file-path parsing changed; review the probe first.')
    if ('std::ifstream in(os::open_path(path), std::ios::binary);' in sha
            and 'std::ifstream f(obn::os::open_path(zip_path), std::ios::binary | std::ios::ate);' in zip_read):
        return 'os.open_path'
    if ('std::ifstream in(path, std::ios::binary);' in sha
            and 'std::ifstream f(zip_path, std::ios::binary | std::ios::ate);' in zip_read):
        return 'utf8_narrow'
    raise ValueError('Upstream file-path handling changed; review/update the isolated path probe first.')


def read_source(root, name, manifest):
    path = root/name
    if not path.is_file(): path = root/name.replace('/', '_')
    data = path.read_bytes()
    manifest[name] = hashlib.sha256(data).hexdigest()
    return data.decode('utf8').replace('\r\n','\n')


def compiler_env(msvc):
    vc = sorted((msvc/'VC/Tools/MSVC').iterdir())[-1]
    sdk = msvc/'Windows Kits/10'
    ver = sorted((sdk/'Include').iterdir())[-1].name
    env = os.environ.copy()
    env['PATH'] = str(vc/'bin/Hostx64/x64')+';'+env['PATH']
    env['INCLUDE'] = ';'.join(str(p) for p in (vc/'include',sdk/'Include'/ver/'ucrt',sdk/'Include'/ver/'shared',sdk/'Include'/ver/'um'))
    env['LIB'] = ';'.join(str(p) for p in (vc/'lib/x64',sdk/'Lib'/ver/'ucrt/x64',sdk/'Lib'/ver/'um/x64'))
    return str(vc/'bin/Hostx64/x64/cl.exe'), env


PREFIX = r'''
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <algorithm>
#include <cstdlib>
#include <fstream>
#include <filesystem>
#include <iostream>
#include <iterator>
#include <map>
#include <sstream>
#include <string>
#include <vector>
#include "obn/json_lite.hpp"
#include "obn/bambu_networking.hpp"
namespace json=obn::json;
using V=json::Value;using O=json::Object;using A=json::Array;
struct Agent {
 std::string lan_ip_for(const std::string&) { return ""; }
 std::string lan_access_code_for(const std::string&) { return ""; }
};
'''

MAIN = r'''
V parsed(const std::string& text) {
 if(text.empty()) return V();
 auto v=json::parse(text);if(!v)throw std::runtime_error("invalid generated JSON");return *v;
}
V describe(const BBL::PrintParams& p) {
 return O{{"use_ams",p.task_use_ams},{"mapping",parsed(p.ams_mapping)},
 {"mapping2",parsed(p.ams_mapping2)},{"mapping_info",parsed(p.ams_mapping_info)},
 {"cloud",parsed(cloud::build_task_body(p,"","1","1",false))}};
}
bool matches(std::ifstream& input) {
 return input.good() && std::string(std::istreambuf_iterator<char>(input),{})=="queue-path-probe";
}
int main(int argc,char** argv) {
 try {
 if(argc!=3)return 2;
 std::ifstream input(argv[2],std::ios::binary);
 auto fixtures=parsed(std::string(std::istreambuf_iterator<char>(input),{}));
 A results;
 if(std::string(argv[1])=="mapping") {
  for(const auto& f:fixtures.as_array()) {
   SubmitCommand sc;sc.device_id="fixture-a1";sc.task_tag="fixture-task";sc.file_path="fixture.3mf";
   sc.supply=f.find("supply").as_string();sc.materials=f.find("materials");sc.plate_index=1;
   Agent agent;BBL::PrintParams current;std::string err;
   if(!build_print_params(sc,&agent,&current,&err))throw std::runtime_error(err);
   auto previous=legacy(f);
   results.emplace_back(O{{"case",f.find("case")},{"standard",describe(current)},{"legacy",describe(previous)}});
  }
 } else if(std::string(argv[1])=="paths") {
  for(const auto& f:fixtures.as_array()) {
   const auto path=f.find("path").as_string();
   // Keep the old narrow expression as a regression control.
   std::ifstream direct(path,std::ios::binary);
   std::ifstream upstream(__UPSTREAM_PATH__,std::ios::binary);
   std::string slurp_error;
   const bool slurp_ok=cloud::slurp_file(path,&slurp_error)=="queue-path-probe" && slurp_error.empty();
   std::ifstream converted(native_narrow(path),std::ios::binary);
   std::ifstream wide(std::filesystem::u8path(path),std::ios::binary);
   std::string extended=path.rfind("\\\\?\\",0)==0?path:"\\\\?\\"+path;
   std::ifstream wide_extended(std::filesystem::u8path(extended),std::ios::binary);
   results.emplace_back(O{{"case",f.find("case")},{"utf8_narrow",matches(direct)},
    {"upstream_open",matches(upstream)},{"upstream_slurp",slurp_ok},
    {"native_narrow_control",matches(converted)},{"utf8_wide",matches(wide)},
    {"utf8_wide_extended_control",matches(wide_extended)},
    {"acp",static_cast<double>(GetACP())},{"utf8_bytes",static_cast<double>(path.size())}});
  }
 } else return 3;
 std::cout<<V(results).dump();return 0;
 }catch(const std::exception& e){std::cerr<<e.what();return 4;}
}
'''


def material(source, slot, kind='PETG'):
    return dict(source_filament_id=str(source), slot_id=slot, type=kind,
                profile_id='GFG99',source_color='#FAFAFAFF',target_color='#FAFAFAFF')


def fixture(name, supply, mapping, used):
    details = [dict(ams=v,targetColor='',filamentId='',filamentType='') for v in mapping]
    mats=[]
    for i in used:
        slot=mapping[i]
        details[i].update(filamentType='PETG',filamentId='GFG99',sourceColor='FAFAFAFF',targetColor='FAFAFAFF')
        mats.append(material(i,f'ams-{slot//4}-slot-{slot%4}' if supply=='ams' else 'external'))
    return dict(case=name,supply=supply,mapping=mapping,detail=details,materials=mats)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--upstream-dir',required=True,type=Path)
    ap.add_argument('--revision',required=True)
    ap.add_argument('--legacy-source',required=True,type=Path)
    ap.add_argument('--msvc-root',required=True,type=Path)
    ap.add_argument('--output',required=True,type=Path)
    args=ap.parse_args()
    if os.name!='nt':raise SystemExit('This Windows probe requires MSVC; it does not test Linux/macOS.')
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=True)
    manifest={}
    queue=read_source(args.upstream_dir,'src/queue_api.cpp',manifest)
    cloud=read_source(args.upstream_dir,'src/cloud_print.cpp',manifest)
    config=read_source(args.upstream_dir,'src/config.cpp',manifest)
    archive=read_source(args.upstream_dir,'src/zip_read.cpp',manifest)
    mode=path_open_mode(queue,archive)
    inc=out/'include/obn';inc.mkdir(parents=True,exist_ok=True)
    for name in ('json_lite.hpp','bambu_networking.hpp') + (('os_compat.hpp',) if mode=='os.open_path' else ()):
        (inc/name).write_text(read_source(args.upstream_dir,'include/obn/'+name,manifest),encoding='utf8')
    (out/'json_lite.cpp').write_text(read_source(args.upstream_dir,'src/json_lite.cpp',manifest),encoding='utf8')
    legacy_text=args.legacy_source.read_text(encoding='utf8')
    manifest['legacy/queue_commands.inc']=hashlib.sha256(args.legacy_source.read_bytes()).hexdigest()
    start=legacy_text.index('                    p.ams_mapping=mapping.dump();A rich;')
    end=legacy_text.index('                    p.task_bed_leveling=',start)
    legacy_body=legacy_text[start:end]
    legacy='''BBL::PrintParams legacy(const V& f) {
BBL::PrintParams p{};p.dev_id="fixture-a1";p.task_name="fixture-task";p.project_name="fixture-task";p.plate_index=1;
auto mapping=f.find("mapping"),detail=f.find("detail");V use_ams(f.find("supply").as_string()=="ams");
'''+legacy_body+'\nreturn p;\n}'
    prefix=PREFIX + ('\n#include \"obn/os_compat.hpp\"\nnamespace os=obn::os;\n' if mode=='os.open_path' else '')
    parts=[prefix,extract(queue,'const json::Value& gv('),extract(queue,'struct SubmitCommand {')+';',
           extract(queue,'bool parse_slot_id(')]
    for signature in ('bool build_mapping_values(', 'std::string flat_mapping_json(', 'std::string snake_mapping2_json(', 'bool build_print_params('):
        parts.append(extract(queue,signature))
    parts.extend([legacy,'namespace cloud {'])
    for signature in ('std::string slurp_file(', 'std::string json_escape(', 'std::string trim(', 'std::string json_or_default(',
                      'bool has_json_payload(', 'std::string ams_slot_pair(', 'std::string ams_mapping2_for_cloud(',
                      'std::string to_bool(', 'std::string build_task_body('):
        parts.append(extract(cloud,signature))
    path_expression='obn::os::open_path(path)' if mode=='os.open_path' else 'path'
    parts.extend(['}',extract(config,'std::string native_narrow('),MAIN.replace('__UPSTREAM_PATH__',path_expression)])
    cpp=out/'probe.cpp';cpp.write_text('\n\n'.join(parts),encoding='utf8')
    cl,env=compiler_env(args.msvc_root)
    cmd=[cl,'/nologo','/std:c++17','/EHsc','/MT','/O2','/utf-8','/DABI_VERSION=0x020300',
         '/I'+str(out/'include'),str(cpp),str(out/'json_lite.cpp'),'/Fe:'+str(out/'probe.exe')]
    compiled=subprocess.run(cmd,cwd=out,env=env,capture_output=True)
    (out/'compile.log').write_bytes(compiled.stdout+compiled.stderr)
    if compiled.returncode:raise SystemExit('Compilation failed; see '+str(out/'compile.log'))
    fixtures=[fixture('ams_4','ams',[3],[0]), fixture('ams_two_materials','ams',[3,1],[0,1]),
              fixture('second_ams','ams',[6],[0]),fixture('external','external',[-1],[0]),
              fixture('sparse_source_9','ams',[-1]*8+[3],[8]),
              fixture('sparse_with_trailing_unused','ams',[-1]*8+[3,-1],[8])]
    (out/'mapping-input.json').write_text(json.dumps(fixtures,ensure_ascii=False),encoding='utf8')
    paths=[]
    names={'ascii':'plain/plate.3mf','chinese':'中文用户/换盘文件.3mf','latin':'Userå/plate.3mf',
           'emoji':'User🌸/plate.3mf','long_ascii':'/'.join(['segment_'+str(i)+'x'*24 for i in range(9)])+'/plate.3mf'}
    for name,suffix in names.items():
        path=out/'files'/suffix
        ext=Path('\\\\?\\'+str(path));ext.parent.mkdir(parents=True,exist_ok=True);ext.write_bytes(b'queue-path-probe')
        paths.append(dict(case=name,path=str(path)))
        if name in ('chinese','emoji','long_ascii'):paths.append(dict(case=name+'_extended',path=str(ext)))
    (out/'path-input.json').write_text(json.dumps(paths,ensure_ascii=False),encoding='utf8')
    outputs={}
    for probe_mode,filename in (('mapping','mapping-input.json'),('paths','path-input.json')):
        run=subprocess.run([str(out/'probe.exe'),probe_mode,str(out/filename)],cwd=out,capture_output=True,check=True)
        rows=json.loads(run.stdout.decode('utf8'));outputs[probe_mode]=rows
        (out/(probe_mode+'-results.json')).write_text(json.dumps(rows,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
    if not outputs['paths'] or not all(row['utf8_wide_extended_control'] for row in outputs['paths']):
        raise SystemExit('Fixture wide-path controls failed; do not interpret narrow-path results.')
    manifest_data=dict(upstream_revision=args.revision,files=manifest,path_open_mode=mode,
                       scope='Extracted parameter builders, actual slurp_file and checked opening expressions; not full hash/ZIP/FTPS functions, installed-library or printer tests.')
    (out/'source-manifest.json').write_text(json.dumps(manifest_data,indent=2)+'\n',encoding='utf8')
    summary=dict(revision=args.revision,mapping_cases=len(fixtures),path_cases=len(paths),
                 parameter_differences=[dict(case=r['case'],fields=[k for k in ('use_ams','mapping','mapping2','mapping_info') if r['standard'][k]!=r['legacy'][k]]) for r in outputs['mapping']],
                 path_results=outputs['paths'],scope=manifest_data['scope'])
    (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n',encoding='utf8')
    print(json.dumps(summary,indent=2))


if __name__=='__main__':main()
