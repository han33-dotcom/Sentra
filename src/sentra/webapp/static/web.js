// Reload the selection when a choice that changes the other choices is made (#216), as Streamlit reruns.
// Without script, the "Load selected data" and "Show" buttons do the same.
document.addEventListener('change', function (event) {
  var target = event.target;
  if (target.matches && target.matches('select[data-autosubmit]') && target.form) {
    target.form.submit();
  }
});

// Wellness board and Reviewer (#217): the embedded page is as tall as its content, so there is no inner
// scroll bar and no fixed height. Same origin, so the frame's document can be measured as it changes.
// A page whose height follows its window would grow with every resize; after a run of growth by the same
// amount the frame stops following it (and keeps its last height) instead of growing without end.
function fitFrame(frame) {
  try {
    var root = frame.contentDocument && frame.contentDocument.documentElement;
    if (!root || frame.dataset.fitStopped) { return; }
    var height = Math.ceil(root.getBoundingClientRect().height);
    var previous = parseInt(frame.style.height, 10) || 0;
    var step = height - previous;
    frame.dataset.fitRun = (step > 0 && String(step) === frame.dataset.fitStep) ? String(+frame.dataset.fitRun + 1) : '0';
    frame.dataset.fitStep = String(step);
    if (+frame.dataset.fitRun >= 5) { frame.dataset.fitStopped = '1'; return; }
    frame.style.height = height + 'px';
  } catch (error) { /* not loaded yet */ }
}
function watchFrame(frame) {
  delete frame.dataset.fitStopped;
  frame.dataset.fitRun = '0';
  fitFrame(frame);
  var root = frame.contentDocument && frame.contentDocument.documentElement;
  if (root && window.ResizeObserver) { new ResizeObserver(function () { fitFrame(frame); }).observe(root); }
}
document.querySelectorAll('iframe[data-fit]').forEach(function (frame) {
  frame.addEventListener('load', function () { watchFrame(frame); });
  if (frame.contentDocument && frame.contentDocument.readyState === 'complete'
      && frame.contentDocument.URL !== 'about:blank') { watchFrame(frame); }
});

// Sign-in page (#268): Show/Hide for the password (the button stays hidden without script), and
// "Signing in…" on the button while the form posts.
document.querySelectorAll('[data-toggle-password]').forEach(function (button) {
  var input = document.getElementById(button.getAttribute('data-toggle-password'));
  if (!input) { return; }
  button.hidden = false;
  button.addEventListener('click', function () {
    var show = input.type === 'password';
    input.type = show ? 'text' : 'password';
    button.textContent = show ? 'Hide' : 'Show';
    button.setAttribute('aria-label', show ? 'Hide password' : 'Show password');
  });
});
document.querySelectorAll('form[data-signing-in]').forEach(function (form) {
  var button = form.querySelector('button[type="submit"]');
  form.addEventListener('submit', function () { if (button) { button.textContent = 'Signing in…'; } });
  window.addEventListener('pageshow', function () { if (button) { button.textContent = 'Sign in'; } });
});
