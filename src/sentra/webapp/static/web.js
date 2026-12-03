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
function fitFrame(frame) {
  try {
    var root = frame.contentDocument && frame.contentDocument.documentElement;
    if (root) { frame.style.height = Math.ceil(root.getBoundingClientRect().height) + 'px'; }
  } catch (error) { /* not loaded yet */ }
}
function watchFrame(frame) {
  fitFrame(frame);
  var root = frame.contentDocument && frame.contentDocument.documentElement;
  if (root && window.ResizeObserver) { new ResizeObserver(function () { fitFrame(frame); }).observe(root); }
}
document.querySelectorAll('iframe[data-fit]').forEach(function (frame) {
  frame.addEventListener('load', function () { watchFrame(frame); });
  if (frame.contentDocument && frame.contentDocument.readyState === 'complete'
      && frame.contentDocument.URL !== 'about:blank') { watchFrame(frame); }
});
