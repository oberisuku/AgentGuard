const fs=require('node:fs'),path=require('node:path');
const root=path.resolve(__dirname,'..'), source=path.join(root,'server','web');
// Keep the bundled motion stylesheet byte-for-byte and normalize checkout line endings elsewhere.
const read=n=>fs.readFileSync(path.join(source,n),'utf8').replace(/\r\n/g,n==='signal.css'?'\r\n':'\n');
const order=[], done=new Set();
function visit(n){
 if(done.has(n))return;done.add(n);
 let src=read(n), names=[...src.matchAll(/export (?:async )?(?:const|function) (\w+)/g)].map(x=>x[1]);
 if(n==='recovery_ledger.js')src='function setupLedger(){}';
 if(n==='api.js')src="const mock=sample();const sessionToken={get:()=>true};const call=async (u,b,m)=>mock(u,m,b,''); const apiClient={get:(u,q)=>call(u,q,'GET'),post:(u,b)=>call(u,b,'POST'),put:(u,b)=>call(u,b,'PUT'),delete:u=>call(u,{},'DELETE'),setMember:()=>{},setToken:()=>{}};";
 if(n==='app.js'){
 src=src.replace('const identity = space.ok ? space.data : null;', 'const identity = {...space.data,is_manager:false,can_rollback:false};').replace('    present(route, identity, isAdmin);',"    for(const a of get('rail').querySelectorAll('nav a'))if(!['work-link','approvals-link','alerts-link','operations-link','rollbacks-link'].includes(a.id))a.hidden=true;present(route,identity,isAdmin); get('who').textContent='离线演示';get('logout').title='退出并重置演示';get('logout').setAttribute('aria-label','退出并重置演示');");
 src=src.slice(0,src.indexOf("form.addEventListener('submit'"))+"form.addEventListener('submit',e=>{e.preventDefault();location.hash='/'});logout.onclick=()=>{location.hash='/home';location.reload()};\n"+src.slice(src.indexOf("window.addEventListener('hashchange'"));
 }
 src=src.replace(/import (\{[^}]+\}) from '\.\/([^']+)';/g,(_,fields,dep)=>{visit(dep);return 'const '+fields+'=modules['+JSON.stringify(dep)+'];'}).replaceAll('export ','');
 order.push('modules['+JSON.stringify(n)+']=(()=>{\n'+src+'\nreturn {'+names.join(',')+'};})();');
}
visit('app.js');const sample=fs.readFileSync(path.join(__dirname,'tour-sample.cjs'),'utf8').replace(/\r\n/g,'\n').split('module.exports=')[0];
const bundle=sample+'\nconst modules={};\n'+order.join('\n');if(bundle.includes('fetch(')||bundle.includes('sessionStorage.')||bundle.includes('</script>'))throw new Error('Demo includes a forbidden dependency');
const content=read('index.html').replace('<html lang=', '<html data-demo lang=').replace(/<script type="module".*script>/,'').replace('<head>',"<head><meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'\">").replace('<link rel="stylesheet" href="./styles.css">',()=>'<style>'+read('styles.css')+'\n'+read('signal.css')+'</style>').replaceAll('./mark.svg','data:image/svg+xml;base64,'+Buffer.from(read('mark.svg')).toString('base64')).replace('id="token" type=', 'id="token" disabled type=').replace('</body>',()=>'<script>\n\'use strict\';\n'+bundle+'\n</script>\n<!-- '+read('lucide-LICENSE.txt').replaceAll('--','–')+' -->\n</body>');
const file=path.join(source,'tour.html');fs.writeFileSync(file+'.tmp',content);fs.renameSync(file+'.tmp',file);console.log('Demo bundled',content.length);
