import {appPage} from '../app-page.js?v=20261117-split1';

const panel = `
  <article class="panel">
    <h2>Your drive</h2>
    <p class="form-note">OnDrive is its own product with its own sign-in. Your Indo Account and your
      drive are separate accounts, so nothing here opens or changes your files.</p>
    <p class="form-note">To open your files, sign in at the drive site with your OnDrive password.</p>
  </article>`;

appPage('ONDRIVE', 'OnDrive', {extra: panel});
