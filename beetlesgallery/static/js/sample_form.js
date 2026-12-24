// The form to edit a sample (templates/lab/edit.html). It works without this: the server looks at everything again.
(function () {
  const form = document.getElementById('sample-form');
  if (!form) return;
  const quietly = { headers: { 'X-Silent-Loading': '1' } };

  // What people wrote in a field before, to choose from: asked for once, when somebody gets there
  form.addEventListener('focusin', function (event) {
    const list = event.target.list;
    if (!list || list.dataset.asked) return;
    list.dataset.asked = 'yes';
    fetch(form.dataset.written + '?field=' + encodeURIComponent(event.target.name), quietly)
      .then(function (answer) { return answer.ok ? answer.json() : Promise.reject(); })
      .then(function (written) { list.append(...written.map(function (text) { return new Option(text); })); })
      .catch(function () { delete list.dataset.asked; });
  });

  // Our species list, while somebody types. What they pick comes in the box, and they can still change it.
  const species = document.getElementById('id_scientificName'), found = form.querySelector('[data-found]');
  if (species && found) {
    let waiting, asked = 0;
    species.addEventListener('input', function () {
      clearTimeout(waiting);
      const mine = ++asked;
      waiting = setTimeout(function () {
        fetch(form.dataset.species + '?q=' + encodeURIComponent(species.value), quietly)
          .then(function (answer) { return answer.ok && !answer.redirected ? answer.text() : ''; })   // not the login page
          .then(function (html) { if (mine === asked) found.innerHTML = html; })
          .catch(function () {});
      }, 200);
    });
    found.addEventListener('click', function (event) {
      const button = event.target.closest('button');
      if (!button) return;
      event.preventDefault();
      asked++;
      species.value = button.dataset.name;
      found.replaceChildren();
      species.focus();
    });
  }

  // What a question offers comes in the box as well. It is not saved yet: that would be an answer to the other questions too.
  form.addEventListener('click', function (event) {
    const offer = event.target.closest('[data-offer]');
    if (!offer) return;
    event.preventDefault();
    const box = offer.closest('[data-field]').querySelector('label :is(input:not([type="hidden"]), textarea)');
    box.value = offer.value;
    box.removeAttribute('aria-invalid');
    offer.closest('[data-problem]').remove();
    (form.querySelector('[aria-invalid="true"]') || box).focus();
  });

  // Some fields are only asked for with a certain choice in another one: a vial number when it is not the next free one
  form.querySelectorAll('[data-when]').forEach(function (field) {
    const choice = form.elements[field.dataset.when], choices = field.dataset.is.split(' ');
    const show = function () { field.hidden = !choices.includes(choice.value); };
    choice.addEventListener('change', show);
    show();
  });

  // Nobody loses what they typed by a click next to it, or saves the same twice by two clicks. Who is still here some seconds after
  // they pressed Save, stopped that: then all is as it was before.
  let unsaved = 'unsaved' in form.dataset, sent = false;
  form.addEventListener('input', function () { unsaved = true; });
  form.addEventListener('submit', function (event) {
    if (sent) { event.preventDefault(); return; }
    unsaved = false;
    sent = true;
    setTimeout(function () { unsaved = true; sent = false; }, 5000);
  });
  window.addEventListener('pageshow', function (event) {
    if (event.persisted && sent) {   // back to a page that was saved, as the browser kept it: it has to say what is there now
      unsaved = false;
      location.replace(location.pathname + location.search);
    }
    sent = false;
  });
  window.addEventListener('beforeunload', function (event) { if (unsaved) event.preventDefault(); });

  // Start at the first question, and in something new at the first field
  const first = form.querySelector('[aria-invalid="true"]') || (form.elements.once && form.querySelector('[data-field] input'));
  if (first) first.focus();
})();
