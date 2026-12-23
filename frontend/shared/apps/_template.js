// Copy this file to <app>.js when an app is added, and change the three values.
// A file whose name starts with _ is never loaded, so this one is only a reminder.
export const APP = {
  key: 'APPKEY',        // the same KEY as backend/app/switchboard/personal/<app>/policy.py
  name: 'App name',
  returns: [
    'https://example.invalid/',   // where this app may send a person after signing in
  ],
};
