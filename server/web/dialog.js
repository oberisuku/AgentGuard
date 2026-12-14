export function askUser(message,value){
 return new Promise(resolve=>{
  const d=document.createElement('dialog');
  d.className='ag-confirm';
  d.innerHTML='<h2>请确认操作</h2><p></p><form method="dialog"><button class="secondary" value="cancel" autofocus>取消</button><button value="ok">确认</button></form>';
  d.querySelector('p').textContent=message;
  if(value!==undefined){
   const box=document.createElement('textarea');box.readOnly=true;box.value=value;
   d.querySelector('form').before(box);d.querySelector('h2').textContent='手动复制';
  }
  function cancel(){d.close('cancel');}
  d.onclose=()=>{removeEventListener('hashchange',cancel);d.remove();resolve(d.returnValue==='ok');};
  addEventListener('hashchange',cancel);document.body.append(d);d.showModal();
  d.querySelector('textarea')?.select();
 });
}
