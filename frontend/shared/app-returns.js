// Where an app may send a person back to after signing in or creating an account.
//
// One file per app, in ./apps/. Adding an app is a copy of ./apps/_template.js, so the list
// cannot drift and nothing has to be remembered. A file whose name starts with _ is never read.
//
// The panel does not use this list - it always opens management/.

import { APP as EYEMAIL } from './apps/eyemail.js?v=2026face1';
import { APP as ONDRIVE } from './apps/ondrive.js?v=2026face1';
import { APP as SANKALPA } from './apps/sankalp.js?v=2026face1';

const APPS = [EYEMAIL, ONDRIVE, SANKALPA];

const BY_KEY = Object.fromEntries(APPS.map((app) => [app.key.toUpperCase(), app]));

export const APP_RETURNS = Object.fromEntries(APPS.map((app) => [app.key.toUpperCase(), app.returns]));

const same = (a, b) => a.replace(/\/+$/, '') === b.replace(/\/+$/, '');

export function returnUrl(app, wanted) {
  const entry = BY_KEY[(app || 'EYEMAIL').toUpperCase()];
  const allowed = entry ? entry.returns : [];
  const match = allowed.find((url) => same(url, wanted || ''));
  return match ? wanted : '';
}

// Which app is asking, from the address: ?app=ONDRIVE. Eyemail when nothing is said.
export function appKey() {
  const params = new URLSearchParams(location.search);
  return (params.get('app') || 'EYEMAIL').toUpperCase();
}

export function returnTo() {
  const params = new URLSearchParams(location.search);
  return returnUrl(params.get('app'), params.get('next'));
}
