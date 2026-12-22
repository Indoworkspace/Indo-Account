import {icon as iconSvg} from '../../shared/icons.js?v=20261117-split1';
import {setup,user,esc} from '../shared/layout.js?v=20261117-split1';

const u=user();
const apps=[
  ['Sankalp','AI Assistant','../apps-data/sankalp/index.html',''],
  ['Eyesearch','Search Engine','../apps-data/eyesearch/index.html','eye'],
  ['Eyebrowse','Browser','../apps-data/eyebrowse/index.html','browse'],
  ['Eyemail','Mail','../apps-data/eyemail/index.html','mail']
];
const homeIcons={security:'shield','personal-info':'id',sankalp:'chat','indo-connect':'plug'};
const asset=name=>iconSvg(homeIcons[name]||'info',22);
const searchItems=[
  {title:'Personal info',description:'Profile, recovery contacts, language and addresses',href:'../personal-info/index.html',keywords:'name photo email mobile birthday gender address'},
  {title:'Security & sign-in',description:'Password, two-step protection and recovery',href:'../security/index.html',keywords:'password otp signin recovery protection'},
  {title:'Devices & sessions',description:'Review and sign out connected devices',href:'../devices/index.html',keywords:'device session chrome android sign out'},
  {title:'Data & privacy',description:'Download data and manage account deletion',href:'../privacy/index.html',keywords:'export download delete privacy data'},
  {title:'Notifications',description:'Choose account alerts and updates',href:'../notifications/index.html',keywords:'alerts email updates news security'},
  {title:'Indo Connect',description:'Apps and websites using Continue with Indo',href:'../indo-connect/index.html',keywords:'connected third party login oauth access'},
  {title:'Help & support',description:'Account help and frequently asked questions',href:'../help-support/index.html',keywords:'help support faq problem'},
  {title:'About & account',description:'Account details and shared-data structure',href:'../account-actions/index.html',keywords:'about account user id created'}
];

setup('home',`<div class="account-search"><label class="search-box" for="account-search">${iconSvg('search',18)}<input id="account-search" type="search" placeholder="Search Indo Account" autocomplete="off" aria-controls="account-search-results" aria-expanded="false"></label><div class="search-results hidden" id="account-search-results" role="listbox"></div></div>
<div class="quick-actions"><a href="../security/index.html">My password</a><a href="../devices/index.html">Devices</a><a href="../apps-data/index.html">My apps</a><a href="../indo-connect/index.html">Indo Connect</a><a href="../privacy/index.html">Data &amp; privacy</a></div>
<section class="home-section"><div class="section-title"><h2>Account overview</h2><span class="badge">Active</span></div><div class="overview-grid">
  <a class="overview-card" href="../security/index.html">${asset('security')}<span class="overview-copy"><b>Security &amp; sign-in</b><small>${u.two_step?'Two-step protection is on.':'Review your protection settings.'}</small></span><span class="card-arrow">›</span></a>
  <a class="overview-card" href="../personal-info/index.html">${asset('personal-info')}<span class="overview-copy"><b>Personal info</b><small>Profile, language, contact details and addresses.</small></span><span class="card-arrow">›</span></a>
  <a class="overview-card" href="../apps-data/index.html">${asset('sankalp')}<span class="overview-copy"><b>App center</b><small>Manage Sankalp, Eyesearch and Eyebrowse.</small></span><span class="card-arrow">›</span></a>
  <a class="overview-card" href="../indo-connect/index.html">${asset('indo-connect')}<span class="overview-copy"><b>Indo Connect</b><small>Review apps and websites using your Indo sign-in.</small></span><span class="card-arrow">›</span></a>
</div></section>
<section class="home-section"><div class="section-title"><h2>Your Indo apps</h2><a href="../apps-data/index.html">View all</a></div><div class="app-list">${apps.map(([name,description,href,kind])=>`<div class="app-card"><div class="app-badge logo">${name.toLowerCase()==='eyemail'?iconSvg('envelope',30):`<img src="../../assets/branding/${name.toLowerCase()}-mark-256.png" alt="">`}</div><div class="app-card-copy"><h3>${esc(name)}</h3><p>${description}</p></div><a class="secondary" href="${href}">Open app space</a></div>`).join('')}</div></section>`);

// Mobile receives the same visual hierarchy as desktop, with generous tap targets.
// Layout for this page lives in frontend/styles.css, with every other page.

const searchInput=document.querySelector('#account-search'),searchResults=document.querySelector('#account-search-results');
function closeSearch(){searchResults.classList.add('hidden');searchResults.replaceChildren();searchInput.setAttribute('aria-expanded','false')}
function renderSearch(){const query=searchInput.value.trim().toLowerCase();if(!query){closeSearch();return}const matches=searchItems.filter(item=>`${item.title} ${item.description} ${item.keywords}`.toLowerCase().includes(query));searchResults.innerHTML=matches.length?matches.map((item,index)=>`<a href="${item.href}" role="option" data-result="${index}"><span><b>${esc(item.title)}</b><small>${esc(item.description)}</small></span><i aria-hidden="true">›</i></a>`).join(''):'<p>No account settings match your search.</p>';searchResults.classList.remove('hidden');searchInput.setAttribute('aria-expanded','true')}
searchInput.addEventListener('input',renderSearch);
searchInput.addEventListener('keydown',event=>{if(event.key==='Escape'){closeSearch();searchInput.blur()}if(event.key==='Enter'){const first=searchResults.querySelector('a');if(first){event.preventDefault();location.href=first.href}}});
document.addEventListener('click',event=>{if(!event.target.closest('.account-search'))closeSearch()});


