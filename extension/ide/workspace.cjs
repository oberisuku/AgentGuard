'use strict';
const fs=require('node:fs');
const {join,resolve,dirname}=require('node:path');
const {createHash}=require('node:crypto');
const {homedir,hostname}=require('node:os');
const hash=value=>createHash('sha256').update(value).digest('hex');
const loader="export { AgentGuardPlugin } from '../agentguard-runtime/index.js';\n";
function project(path) {
  const root=fs.realpathSync.native(path);
  const key=process.platform==='win32'?root.toLowerCase():root;
  const config=join(root,'.codeartsdoer');
  const plugin=join(config,'plugin');
  const entry=join(plugin,'index.js');
  const runtime=join(config,'agentguard-runtime');
  const profile=join(homedir(),'.agentguard','projects',hash(key).slice(0,20),'profile.json');
  const prefix='codearts-'+hash(JSON.stringify([hostname(),key])).slice(0,20);
  return {root,config,plugin,entry,runtime,profile,prefix};
}
function state(p) {
  if(!fs.existsSync(p.entry))return 'missing';
  const source=fs.readFileSync(p.entry,'utf8');
  if(source.trim()===loader.trim()){
    if(!fs.existsSync(join(p.runtime,'index.js')) || !fs.existsSync(join(p.runtime,'node_modules/ws/package.json')))return 'broken';
    return fs.existsSync(p.profile)?'ready':'profile';
  }
  return source.includes('AgentGuardPlugin')?'legacy':'conflict';
}
function install(p,bundle) {
  if(state(p)!=='missing')throw Error('当前目录已有插件入口，未覆盖。');
  for(const dir of [p.config,p.plugin]){
    if(!fs.existsSync(dir))fs.mkdirSync(dir);
    if(fs.realpathSync.native(dir)!==dir)throw Error('请使用非链接的项目配置目录。');
  }
  const pkg=join(p.plugin,'package.json');
  if(fs.existsSync(pkg)&&JSON.parse(fs.readFileSync(pkg,'utf8')).type!=='module')throw Error('插件目录模块类型不兼容。');
  if(fs.existsSync(p.runtime))throw Error('运行目录已存在，未覆盖。请检查 .codeartsdoer/agentguard-runtime。');
  const tmp=fs.mkdtempSync(join(p.config,'.ag-stage-'));
  try {
    function copy(src,dst){
      for(const item of fs.readdirSync(src,{withFileTypes:true})){
        const from=join(src,item.name), to=join(dst,item.name);
        if(item.isDirectory()){fs.mkdirSync(to);copy(from,to);}
        else if(item.isFile())fs.writeFileSync(to,fs.readFileSync(from),{flag:'wx'});
        else throw Error('扩展包含无效文件。');
      }
    }
    copy(bundle,tmp);
    for(const name of ['index.js','node_modules/ws/package.json','package.json'])fs.accessSync(join(tmp,name));
    if(!fs.existsSync(pkg))fs.writeFileSync(pkg,'{"type":"module"}',{flag:'wx'});
    fs.renameSync(tmp,p.runtime);
    fs.writeFileSync(p.entry,loader,{flag:'wx'});
  } finally {fs.rmSync(tmp,{recursive:true,force:true});}
}
module.exports={project,state,install};
