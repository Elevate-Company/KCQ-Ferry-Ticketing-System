// Admin login (Jazzmin): show that signing in is in progress and stop a second press.
document.addEventListener('DOMContentLoaded', function () {
  var form = document.querySelector('form[action*="login"]') || document.querySelector('.login-box form');
  if (!form) return;
  form.addEventListener('submit', function () {
    var button = form.querySelector('button[type="submit"]');
    if (!button || button.disabled) return;
    // Disable after the browser has taken the form data, so the post still goes out.
    setTimeout(function () {
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
      button.innerHTML = '<span class="spinner-border spinner-border-sm mr-2" role="status" aria-hidden="true"></span>Signing in…';
    }, 0);
  });
});
