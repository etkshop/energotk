const search=document.querySelector('#search'),list=document.querySelector('#rows');
let timer,request;
async function refresh(){
 request?.abort();
 request=new AbortController();
 const url=new URL(location.href);
 url.search=new URLSearchParams(new FormData(search));
 history.replaceState(null,'',url);
 url.searchParams.set('sidebar','1');
 try{
  const result=await fetch(url,{signal:request.signal,cache:'no-store'});
  if(result.redirected){location.reload();return}
  if(result.ok){
   const fragment=document.createElement('template');
   fragment.innerHTML=await result.text();
   const folders=fragment.content.querySelector('#newFolders'),menu=document.querySelector('#folderMenu');
   const expanded=Array.from(menu.querySelectorAll('details'),node=>node.open);
   document.querySelector('#late-link').innerHTML=fragment.content.querySelector('#newLate').innerHTML;
   menu.innerHTML=folders.innerHTML;
   menu.querySelectorAll('details').forEach((node,i)=>node.open=expanded[i]??node.open);
   document.querySelector('#draftCount').textContent=folders.dataset.count;
   list.innerHTML=fragment.content.querySelector('#newRows').innerHTML;
  }
 }catch(error){if(error.name!=='AbortError')console.warn('Список не обновлён')}
}
search.oninput=()=>{search.elements.page.value=1;clearTimeout(timer);request?.abort();timer=setTimeout(refresh,200)};
search.onsubmit=e=>{e.preventDefault();refresh()};
setInterval(()=>{if(!document.hidden&&!search.contains(document.activeElement))refresh()},5000);
let active;
document.addEventListener('pointerover',e=>{active=e.target.closest('article')||active});
document.addEventListener('keydown',e=>{
 if(e.code==='KeyK'&&(e.ctrlKey||e.metaKey)){e.preventDefault();search.elements.s.focus();return}
 if(e.target.closest('input,textarea,select,dialog')||e.target.isContentEditable||e.ctrlKey||e.metaKey||e.altKey||e.repeat)return;
 const key={KeyR:'reply',KeyA:'all',KeyF:'forward',KeyE:'archive',Backspace:'trash',Digit3:e.shiftKey?'spam':null}[e.code];
 const article=e.target.closest('article')||active||document.querySelector('article:last-of-type');
 if(key&&article){e.preventDefault();article.querySelector('button[value="'+key+'"]').click()}
 if(e.code==='Escape'&&article)location.assign(document.querySelector('.conversation>a').href);
});
