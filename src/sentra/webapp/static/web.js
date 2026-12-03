// Reload the selection when a choice that changes the other choices is made (#216), as Streamlit reruns.
// Without script, the "Load selected data" and "Show" buttons do the same.
document.addEventListener('change', function (event) {
  var target = event.target;
  if (target.matches && target.matches('select[data-autosubmit]') && target.form) {
    target.form.submit();
  }
});
