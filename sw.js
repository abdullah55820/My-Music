const C='soundflow-v2',IMG='sf-img-v1',API='sf-api-v1';
const IMG_HOSTS=['i.ytimg.com','yt3.googleusercontent.com','lh3.googleusercontent.com','yt3.ggpht.com','i9.ytimg.com'];
const MAX_IMG=4000,MAX_API=400;
async function trim(name,max){
  try{const c=await caches.open(name),k=await c.keys();if(k.length>max)await Promise.all(k.slice(0,k.length-max).map(r=>c.delete(r)))}catch(e){}
}
self.addEventListener('install',e=>{
  self.skipWaiting();
  e.waitUntil(caches.open(C).then(c=>c.addAll(['/','/index.html'])).catch(()=>{}));
});
self.addEventListener('activate',e=>{
  e.waitUntil(caches.keys().then(k=>Promise.all(k.filter(x=>![C,IMG,API].includes(x)).map(x=>caches.delete(x)))).then(()=>self.clients.claim()));
});
self.addEventListener('fetch',e=>{
  const r=e.request;
  if(r.method!=='GET')return;
  const u=new URL(r.url);
  /* covers: first from the phone, downloaded once */
  if(IMG_HOSTS.includes(u.hostname)){
    e.respondWith((async()=>{
      const c=await caches.open(IMG),hit=await c.match(r.url);
      if(hit)return hit;
      try{
        const res=await fetch(r.url,{mode:'cors',credentials:'omit'});
        if(res.ok){c.put(r.url,res.clone());if(Math.random()<.05)trim(IMG,MAX_IMG)}
        return res;
      }catch(err){
        try{return await fetch(r)}catch(e2){return Response.error()}
      }
    })());
    return;
  }
  if(u.origin!==location.origin)return;
  /* chart / radio lists: show the saved list at once, refresh it in the background */
  if(u.pathname==='/api/charts'&&!u.search.includes('src=debug')){
    e.respondWith((async()=>{
      const c=await caches.open(API),hit=await c.match(r.url);
      const net=fetch(r).then(res=>{if(res.ok){c.put(r.url,res.clone());if(Math.random()<.1)trim(API,MAX_API)}return res}).catch(()=>null);
      if(hit){e.waitUntil(net);return hit}
      return (await net)||Response.error();
    })());
    return;
  }
  e.respondWith(
    fetch(r).then(res=>{
      if(res.ok){const cp=res.clone();caches.open(C).then(c=>c.put(r,cp))}
      return res;
    }).catch(()=>caches.match(r).then(m=>m||caches.match('/index.html')))
  );
});
