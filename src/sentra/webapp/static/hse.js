// HSE pages: a filter change reloads the page (site, date, worker, period). Without script, a Show button does it.
document.addEventListener('change', function (event) {
  var target = event.target;
  if (target.matches && target.matches('[data-autosubmit]') && target.form) {
    target.form.submit();
  }
});
