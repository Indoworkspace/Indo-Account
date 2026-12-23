// Where an app may send a person back to after signing in or creating an account.
//
// One file, so sign in and sign up can never disagree. A full URL is accepted only when it
// belongs to the app that asked, and nothing outside this map is ever followed.
//
// Adding an app later: give it its own line. The panel never uses this list - it always opens
// management/.

export const APP_RETURNS = {
  EYEMAIL: [
    'https://eyemail.indoworkspace.in/personal/mail/',
    'https://eyemail.indoworkspace.in/business/client/mail/',
  ],
};

export function returnUrl(app, wanted) {
  const allowed = APP_RETURNS[(app || 'EYEMAIL').toUpperCase()] || [];
  return allowed.includes(wanted || '') ? wanted : '';
}

export function returnTo() {
  const params = new URLSearchParams(location.search);
  return returnUrl(params.get('app'), params.get('next'));
}
