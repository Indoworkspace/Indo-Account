import {Store} from '../../shared/session-store.js?v=20261117-split1';
import {icon,iconStyle} from '../../shared/icons.js?v=20261117-split1';
import {Api} from '../../shared/api-client.js?v=20261117-split1';

// The app trades its own token for a short-lived account session and opens this panel
// with it in the fragment. Adopt it before any page decides to redirect, so every
// panel page opens already signed in and nothing has to wait.
const handedPanel=/[#&]panel_token=([^&]+)/.exec(location.hash||'');
if(handedPanel){
  Api.setSession(decodeURIComponent(handedPanel[1]));
  sessionStorage.setItem('indo_app_panel','1');
  history.replaceState({},'',location.pathname+location.search);
}
// The pass lives in sessionStorage, which belongs to this tab and dies with it. It must
// NOT be cleared on pagehide: moving between panel pages is the same tab, and clearing it
// there is what made every second page ask for a password again.
if(sessionStorage.getItem('indo_app_panel')==='1'&&!Store.current()){
  try{Store.adoptIdentity(await Api.me())}catch(error){/* the page shows its own error */}
}

const groups=[
  {title:'Account',items:[['home','Home'],['personal-info','Personal info'],['security','Security & sign-in'],['devices','Devices'],['privacy','Data & privacy'],['notifications','Notifications']]},
  {title:'Connections',items:[['indo-connect','Indo Connect']]},
  {title:'App center',items:[['apps','Apps']]},
  {title:'More',items:[['help-support','Help & support'],['account-actions','About & account']]}
];
const paths={home:'home','personal-info':'personal-info',security:'security',devices:'devices',privacy:'privacy',notifications:'notifications','indo-connect':'indo-connect',apps:'apps-data',sankalp:'apps-data/sankalp',eyesearch:'apps-data/eyesearch',eyebrowse:'apps-data/eyebrowse',eyemail:'apps-data/eyemail','help-support':'help-support','account-actions':'account-actions'};
const navIcon={home:'home','personal-info':'id',security:'shield',devices:'devices',privacy:'database',notifications:'bell','indo-connect':'plug',apps:'browser',sankalp:'chat',eyesearch:'search',eyebrowse:'browser',eyemail:'envelope','help-support':'lifebuoy','account-actions':'info'};
const $=s=>document.querySelector(s),esc=(v='')=>{const e=document.createElement('div');e.textContent=v;return e.innerHTML},initials=s=>s.split(' ').map(x=>x[0]).join('').slice(0,2).toUpperCase();
const avatarContent=u=>u.profile_photo?`<img src="${esc(u.profile_photo)}" alt="${esc(u.full_name)} profile photo">`:initials(u.full_name);

export {Store,esc,$};
const emptyUser=()=>({
  full_name:'',nickname:'',profile_photo:'',eyemail_id:'',secondary_email:'',phone:'',dob:'',language:'kn',gender:'',two_step:false,
  sessions:[],notifications:{security:false,signin:false,updates:false,billing:false,news:false},billing:{company:'',gstin:'',address:'',state:''},invoices:[],apps:{
    SANKALPA:{name:'Sankalp',status:'Paused',connected:false,data:{history:[],saved:[],memory:[],preferences:{}}},
    EYESEARCH:{name:'Eyesearch',status:'Paused',connected:false,data:{history:[],saved:[],memory:[],preferences:{}}},
    EYEBROWSE:{name:'Eyebrowse',status:'Paused',connected:false,data:{history:[],saved:[],memory:[],preferences:{}}}
  }
});
export const user=()=>Store.current()||emptyUser();

// The footer only appears once the page is scrolled to its end, so it never covers content
// and never repeats the top bar while you read. Two triggers are used on purpose: an
// observer where it exists, and a plain scroll check everywhere else, because some WebViews
// deliver one and not the other.
function watchFooter(){
  const footer=document.getElementById('panel-footer'),sentinel=document.getElementById('footer-sentinel');
  if(!footer)return;
  const update=()=>{
    const doc=document.documentElement;
    const atEnd=window.innerHeight+window.scrollY>=doc.scrollHeight-36;
    footer.classList.toggle('visible',atEnd);
  };
  if(!window.__indoFooterWatch){
    window.__indoFooterWatch=true;
    let settle=0;
    const onScroll=()=>{update();clearTimeout(settle);settle=setTimeout(update,90)};
    addEventListener('scroll',onScroll,{passive:true});
    addEventListener('resize',onScroll,{passive:true});
    if(typeof IntersectionObserver==='function'&&sentinel){
      new IntersectionObserver(entries=>{
        entries.forEach(entry=>footer.classList.toggle('visible',entry.isIntersecting));
      },{threshold:0}).observe(sentinel);
    }
    window.__indoFooterUpdate=update;
  }
  (window.__indoFooterUpdate||update)();
}

export function setup(active,content,prefix='../'){
  const signedIn=Store.current();
  // An app can open this panel with its own token in the fragment. That token is a
  // valid session for one app box even though no browser-local profile exists yet,
  // so never bounce to sign-in when the page was opened that way.
  const appScoped=sessionStorage.getItem('indo_app_panel')==='1';
  if(!signedIn&&!appScoped){location.replace(`${prefix}../login/index.html`);return}
  const signInPage=`${prefix}../login/index.html`;
  // An app-scoped panel must never run the browser validation: it would call
  // /api/v1/me with an app token, get 401 by design, and bounce to sign-in.
  if(!appScoped){
    if(!window.__indoValidateSession){
      let pending=null;
      window.__indoValidateSession=()=>{
        if(pending)return pending;
        pending=Store.refresh().catch(()=>{if(!Store.current())location.replace(signInPage)}).finally(()=>{pending=null});
        return pending;
      };
      addEventListener('focus',()=>window.__indoValidateSession());
      addEventListener('pageshow',event=>{if(event.persisted)window.__indoValidateSession()});
    }
    if(!window.__indoSessionValidated)window.__indoValidateSession();
  }
  const u=signedIn;
  const nav=groups.map(group=>`<div class="nav-group"><p class="nav-title">${group.title}</p><nav class="nav">${group.items.map(([key,label])=>`<a class="${key===active?'active':''}" href="${prefix}${paths[key]}/index.html"><span class="nav-icon icon-${key}">${icon(navIcon[key]||'info',20)}</span>${label}</a>`).join('')}</nav></div>`).join('');
  const activeKey=['sankalp','eyesearch','eyebrowse','eyemail'].includes(active)?'apps':active;
  const railNav=groups.flatMap(group=>group.items).map(([key,label])=>`<a class="rail-link ${key===activeKey?'active':''}" href="${prefix}${paths[key]}/index.html"${key===activeKey?' aria-current="page"':''}>${label}</a>`).join('');
  const profileMotion=`<div class="avatar-motion" aria-hidden="true"><span class="paint paint-blue"></span><span class="paint paint-green"></span><span class="paint paint-purple"></span><span class="paint paint-pink"></span><span class="paint paint-gold"></span><span class="paint paint-star">✦</span></div>`;
  document.body.innerHTML=`<link rel="stylesheet" href="${prefix}../styles.css?v=2026face2"><div class="account-shell"><button class="menu-toggle" id="menu-toggle" type="button" aria-label="Open menu" aria-expanded="false" aria-controls="management-menu"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg></button><aside class="rail" id="management-menu"><a class="brand" href="${prefix}home/index.html"><img class="mark" src="${prefix}../assets/branding/indo-mark.png" alt="" width="26" height="26"><span>Indo Account</span></a><nav class="rail-nav" aria-label="Sections">${railNav}</nav><div class="rail-account"><button class="rail-user" id="account-toggle" type="button" aria-expanded="false" aria-haspopup="true" aria-controls="account-panel"><span class="avatar">${avatarContent(u)}</span><span class="rail-user-text"><b>${esc(u.full_name||u.eyemail_id)}</b><small>${esc(u.eyemail_id)}</small></span><svg class="chev" viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button><div class="account-panel" id="account-panel" hidden><div class="account-id"><b>${esc(u.full_name)}</b><span>${esc(u.eyemail_id)}</span></div><a class="account-link" href="${prefix}personal-info/index.html">Personal info</a><a class="account-link" href="${prefix}security/index.html">Security &amp; sign-in</a><button class="account-signout" id="signout" type="button">Sign out</button></div></div></aside><div class="menu-scrim" id="menu-scrim"></div><main class="layout"><section class="content"><div class="profile-strip"><div class="profile-main">${profileMotion}<span class="avatar">${avatarContent(u)}</span><h1>${esc(u.full_name)}</h1><p>${esc(u.eyemail_id)}</p></div></div>${content}</section></main><div id="footer-sentinel" aria-hidden="true"></div><footer class="panel-footer" id="panel-footer"><span><span class="powered">Powered by</span> <span class="workspace">Indo Workspace</span></span></footer></div><div id="modal-root"></div>`;
  watchFooter();
  // One stylesheet for every page lives in frontend/styles.css, linked above.
  $('#signout').onclick=async()=>{const button=$('#signout');button.disabled=true;try{await Store.signout()}finally{location.replace(`${prefix}../login/index.html`)}};
  const menu=$('#management-menu'),toggle=$('#menu-toggle'),scrim=$('#menu-scrim');
  const accountToggle=$('#account-toggle'),accountPanel=$('#account-panel');
  if(accountToggle&&accountPanel){
    const closeAccount=()=>{accountPanel.hidden=true;accountToggle.setAttribute('aria-expanded','false')};
    accountToggle.onclick=event=>{event.stopPropagation();const open=accountPanel.hidden;accountPanel.hidden=!open;accountToggle.setAttribute('aria-expanded',String(open))};
    document.addEventListener('click',event=>{if(!accountPanel.hidden&&!accountPanel.contains(event.target))closeAccount()});
    document.addEventListener('keydown',event=>{if(event.key==='Escape'&&!accountPanel.hidden)closeAccount()});
  }
  if(menu&&toggle&&scrim){
  const closeMenu=(returnFocus=false)=>{menu.classList.remove('open');scrim.classList.remove('show');document.body.classList.remove('menu-open');toggle.setAttribute('aria-expanded','false');toggle.setAttribute('aria-label','Open menu');if(returnFocus)toggle.focus()};
  toggle.onclick=()=>{const open=!menu.classList.contains('open');menu.classList.toggle('open',open);scrim.classList.toggle('show',open);document.body.classList.toggle('menu-open',open);toggle.setAttribute('aria-expanded',String(open));toggle.setAttribute('aria-label',open?'Close menu':'Open menu')};
  scrim.onclick=()=>closeMenu();
  menu.querySelectorAll('a').forEach(link=>link.addEventListener('click',()=>closeMenu()));
  document.addEventListener('keydown',event=>{if(event.key==='Escape'&&menu.classList.contains('open'))closeMenu(true)});
  addEventListener('resize',()=>{if(innerWidth>760&&menu.classList.contains('open'))closeMenu()});
  }
}
export function toast(message){const e=document.createElement('div');e.className='toast';e.textContent=message;document.body.append(e);setTimeout(()=>e.remove(),3000)}
let modalCleanup=()=>{};
export function modal(title,body,onConfirm,danger=false){
  modalCleanup();
  const root=$('#modal-root'),previous=document.activeElement,controller=new AbortController();
  root.innerHTML=`<div class="modal-backdrop"><section class="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><h2 id="modal-title">${esc(title)}</h2>${body}<div class="modal-actions"><button class="secondary" id="cancel" type="button">Cancel</button><button class="${danger?'danger':'primary'}" id="confirm" type="button">Confirm</button></div></section></div>`;
  const backdrop=root.querySelector('.modal-backdrop'),dialog=root.querySelector('.modal'),cancel=$('#cancel'),confirm=$('#confirm');
  const close=()=>{controller.abort();root.innerHTML='';modalCleanup=()=>{};if(previous instanceof HTMLElement)previous.focus()};
  modalCleanup=close;
  cancel.onclick=close;
  confirm.onclick=()=>{if(onConfirm()!==false)close()};
  backdrop.addEventListener('click',event=>{if(event.target===backdrop)close()},{signal:controller.signal});
  document.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();close();return}if(event.key==='Tab'){const focusable=[...dialog.querySelectorAll('button,input,select,textarea,a[href]')].filter(element=>!element.disabled&&!element.hidden);if(!focusable.length)return;const first=focusable[0],last=focusable.at(-1);if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus()}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus()}}},{signal:controller.signal});
  requestAnimationFrame(()=>{(dialog.querySelector('input:not([type="hidden"]),select,textarea')||cancel).focus()});
}
export function download(data,name){const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'})),a=document.createElement('a');a.href=url;a.download=name;a.click();URL.revokeObjectURL(url);toast('Download started.')}
