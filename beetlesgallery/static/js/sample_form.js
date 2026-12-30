// The form to edit a sample (templates/lab/edit.html). It works without this: the server looks at everything again.
(function () {
  const form = document.getElementById('sample-form');
  if (!form) return;
  const quietly = { headers: { 'X-Silent-Loading': '1' } };
  const save = form.querySelector('[data-testid="save"]'), bar = form.querySelector('[data-bar]');
  const ANY = ':is(input:not([type="hidden"]), textarea, select)', NOT_SHOWN = '[data-when][hidden], details:not([open])';
  const boxes = function () {
    return Array.from(form.querySelectorAll('[data-field] ' + ANY)).filter(function (box) { return !box.closest(NOT_SHOWN); });
  };
  const tellAboutLogin = function (isGone) { bar.querySelector('[data-no-login]').hidden = !isGone; };
  const ask = function (address, name, said) {   // the answer, or null when that is not one: the login page, or no connection
    return fetch(address + '?' + name + '=' + encodeURIComponent(said), quietly)
      .then(function (answer) {
        tellAboutLogin(answer.redirected);
        return answer.ok && !answer.redirected ? answer : null;
      })
      .catch(function () { return null; });
  };

  // This page came back with questions. Back, or to load it again, does not send all of it once more
  if ('unsaved' in form.dataset) history.replaceState(null, '', location.href);

  // What still needs an answer, from the top of the page to the bottom. The bar with the buttons is always in view, and says it too.
  const left = form.querySelector('[data-left]');
  const problems = function () {
    return Array.from(form.querySelectorAll('[data-problem]')).filter(function (problem) { return !problem.closest('[data-when][hidden]'); });
  };
  const boxOf = function (inside) {
    const field = inside.closest('[data-field]');
    return field && field.querySelector('label ' + ANY);
  };
  const show = function (problem) {
    const box = boxOf(problem), more = problem.closest('details');
    if (more) more.open = true;
    problem.dataset.seen = 'yes';
    (box ? problem.closest('[data-field]') : problem).scrollIntoView({ block: 'center' });
    if (box) box.focus({ preventScroll: true });
  };
  const count = function () {
    if (!left) return;
    left.hidden = !problems().length;
    left.querySelector('[data-names]').textContent = problems().map(function (problem) {
      const box = boxOf(problem);
      return box ? box.closest('label').firstChild.textContent.trim() : 'the message above';
    }).join(', ');
  };
  const settle = function (field) {   // somebody has changed what it says, so there is no question about it now
    const problem = field && field.querySelector('[data-problem]');
    if (!problem) return;
    delete problem.dataset.problem;
    boxOf(problem).removeAttribute('aria-invalid');
    count();
  };
  const put = function (box, text) {
    box.value = text;
    box.dispatchEvent(new Event('input', { bubbles: true }));
  };
  if (left) {
    left.querySelector('[data-next]').addEventListener('click', function (event) {
      const at = problems().findIndex(function (problem) { return boxOf(problem) === document.activeElement; });
      event.preventDefault();
      show(problems()[at + 1] || problems()[0]);
    });
  }

  // To save again is an answer to every question, so each of them has to be in view first, above the bar
  const looking = new IntersectionObserver(function (seen) {
    seen.forEach(function (one) { if (one.isIntersecting) one.target.dataset.seen = 'yes'; });
  }, { threshold: 0.9, rootMargin: '0px 0px -' + (bar.offsetHeight + 16) + 'px 0px' });
  problems().forEach(function (problem) { looking.observe(problem); });

  // What people wrote in a field before, to choose from: asked for once, when somebody gets there
  form.addEventListener('focusin', function (event) {
    const list = event.target.list;
    if (!list || list.dataset.asked) return;
    list.dataset.asked = 'yes';
    ask(form.dataset.written, 'field', event.target.name)
      .then(function (answer) { return answer.json(); })
      .then(function (written) { list.append(...written.map(function (text) { return new Option(text); })); })
      .catch(function () { delete list.dataset.asked; });
  });

  // Look something up while somebody types: `found` shows what there is, for what is in the box now. Returns what does it at once.
  const whileTyping = function (box, address, name, found) {
    let waiting;
    const lookUp = function () {
      const said = box.value;
      ask(address, name, said).then(function (answer) { if (answer && box.value === said) found(answer); });
    };
    box.addEventListener('input', function (event) {
      clearTimeout(waiting);
      waiting = setTimeout(lookUp, event.isTrusted ? 200 : 0);   // else put() did it, and nobody is typing
    });
    return lookUp;
  };

  // Our species list. What they pick comes in the box, and they can still change it. What there is about the one in the box stands
  // with the tools for who is not sure.
  const species = document.getElementById('id_scientificName'), found = form.querySelector('[data-found]');
  if (species && found) {
    whileTyping(species, form.dataset.species, 'q', function (answer) {
      answer.text().then(function (html) {
        found.innerHTML = html;
        form.querySelector('[data-about]').replaceChildren(...found.querySelectorAll('[data-testid="about-asked"]'));
      });
    });
    found.addEventListener('click', function (event) {
      const button = event.target.closest('button');
      if (!button) return;
      event.preventDefault();
      put(species, button.dataset.name);
      found.replaceChildren();
      species.focus();
    });
    const walk = function (event) {   // with the arrows into the list and back
      const all = [species, ...found.querySelectorAll('button')], step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
      if (event.key === 'Escape') {
        found.replaceChildren();
        species.focus();
      } else if (step && all.length > 1) {
        event.preventDefault();
        all[(all.indexOf(document.activeElement) + step + all.length) % all.length].focus();
      }
    };
    species.addEventListener('keydown', walk);
    found.addEventListener('keydown', walk);
  }

  // Where a place is, when somebody was there before: then the rest of it comes along with one click. But not the coordinates when
  // some are there: those are of this very spot. When there is only one place with this name, its country, state and county come along
  // by themselves as soon as somebody goes on to another box, if they can see it. The page says so, and one click empties them again.
  // As soon as the place becomes another one, all that came along with it goes. What somebody changes or empties is theirs from then on.
  const place = document.getElementById('id_locality'), there = form.querySelector('[data-there]');
  const isStill = function (pair) { return pair[0].value === pair[1]; };
  let filled = [], fillIn = function () {};   // filled: [a box that got something along with the place, what came in it]
  if (place && there) {
    const kept = form.elements.filled, AROUND = ['county', 'stateProvince', 'country'];
    let known = [], from = '';   // the places with the name that is in the box, and the one that the boxes were filled in from
    const boxFor = function (name) { return document.getElementById('id_' + name); };
    const line = function (text, look) {
      return Object.assign(document.createElement('p'), { className: 'mt-2 w-full ' + look, textContent: text });
    };
    const button = function (text, act) {
      const made = Object.assign(document.createElement('button'), { type: 'button', textContent: text, className: 'btn-secondary mt-1 min-h-11 text-left' });
      made.addEventListener('click', act);
      return made;
    };
    const toFill = function (one) {   // [the box, what comes in it]
      return AROUND.concat('coordinates').filter(function (name) { return one.says[name]; })
        .map(function (name) { return [boxFor(name), one.says[name]]; })
        .filter(function (pair) { return !isStill(pair) && !(pair[0].name === 'coordinates' && pair[0].value); });
    };
    const goOn = function () {   // to the first empty box after the place
      const empty = boxes().find(function (box) { return !box.value && box.compareDocumentPosition(place) & Node.DOCUMENT_POSITION_PRECEDING; });
      (empty || place).focus();
    };
    const isTheSpot = function (one) { return toFill(one).every(function (pair) { return pair[0].name === 'coordinates'; }); };
    const fill = function (pairs) {
      from = place.value.trim();
      filled = filled.concat(pairs);
      pairs.forEach(function (pair) { put(pair[0], pair[1]); });
    };
    const takeBack = function () {
      filled.filter(isStill).forEach(function (pair) { put(pair[0], ''); });
      filled = [];
      from = '';
    };
    const tell = function () {   // what came in the boxes, and what else there is
      const others = known.filter(function (one) { return toFill(one).length; }), still = filled.filter(isStill);
      kept.value = filled.length ? JSON.stringify([from, filled.map(function (pair) { return [pair[0].name, pair[1]]; })]) : '';
      there.replaceChildren(
        ...still.length ? [line('Filled in, as in other samples from ' + from + ': ' + still.map(function (pair) { return pair[1]; }).join(', ') + '.', 'text-sm text-gray-700'),
          button('Empty these again', function () {
            takeBack();
            known = [];
            tell();
            goOn();
          })] : [],
        ...others.every(isTheSpot) ? [] : [line('Written before. Choose one to fill in the rest:', 'text-xs text-gray-500')],
        ...others.map(function (one) {
          const isSpot = isTheSpot(one);
          return button(isSpot ? 'Add coordinates ' + one.says.coordinates : one.text, function () {
            if (!isSpot) takeBack();
            fill(toFill(one));
            known = [];
            tell();
            goOn();
          });
        }));
    };
    const around = function () {   // the only place with this name
      return known.length === 1 ? toFill(known[0]).filter(function (pair) { return pair[0].name !== 'coordinates'; }) : [];
    };
    fillIn = function () {   // true when it did
      const isFree = AROUND.every(function (name) {
        const box = boxFor(name), came = filled.find(function (pair) { return pair[0] === box; });
        return came ? isStill(came) : !box.value;
      });
      if (!isFree || !around().length) return false;
      takeBack();
      fill(around());
      tell();
      return true;
    };
    const wentOn = function () {   // to another box, and not to a button: who saves now, saves what they see
      const box = document.activeElement, its = there.getBoundingClientRect();
      const isInView = its.bottom > 72 && its.top < window.innerHeight;   // 72: the bar at the top of the page
      if (sent || box === place || !isInView || !boxes().includes(box) || !fillIn()) return;
      if (filled.some(function (pair) { return pair[0] === box; })) box.select();   // what they type now comes instead
    };
    place.addEventListener('input', function () {
      known = [];   // what was offered is about another place
      if (!place.value.trim().toLowerCase().startsWith(from.toLowerCase())) takeBack();   // "Old Mill, 3 km N" is still there
      tell();
    });
    form.addEventListener('input', function (event) {
      if (filled.some(function (pair) { return pair[0] === event.target; })) tell();
    });
    form.addEventListener('focusin', wentOn);
    const lookUp = whileTyping(place, form.dataset.places, 'called', function (answer) {
      answer.json().then(function (places) {
        known = places;
        tell();
        wentOn();   // when they were faster than the answer
      });
    });
    if (kept.value) {   // this page came back with questions
      const before = JSON.parse(kept.value);
      from = before[0];
      filled = before[1].map(function (pair) { return [boxFor(pair[0]), pair[1]]; });
      tell();
    }
    // The questions can be about a county or a state that is not where this place was so far: one click puts all of that right
    if (problems().length && AROUND.some(function (name) { return boxFor(name).value; })) lookUp();
  }

  // Names of people from several cells or lines: a browser would make one person of them
  form.addEventListener('paste', function (event) {
    const box = event.target, text = event.clipboardData.getData('text').trim();
    if (!box.matches('[data-people]') || !/[\r\n\t]/.test(text)) return;
    event.preventDefault();
    box.setRangeText(text.split(/[\s;]*[\r\n\t][\s;]*/).join('; '), box.selectionStart, box.selectionEnd, 'end');
    box.dispatchEvent(new Event('input', { bubbles: true }));
  });

  // What a question offers comes in the box as well. It is not saved yet: that would be an answer to the other questions too.
  form.addEventListener('click', function (event) {
    const offer = event.target.closest('[data-offer]');
    if (!offer) return;
    event.preventDefault();
    const box = boxOf(offer);
    put(box, offer.value);
    offer.closest('[data-testid="problem"]').remove();
    if (problems().length) show(problems()[0]); else box.focus();
  });

  // Some fields are only asked for with a certain choice in another one: a vial number when it is not the next free one
  form.querySelectorAll('[data-when]').forEach(function (field) {
    const choice = document.getElementById('id_' + field.dataset.when), choices = field.dataset.is.split(' ');
    const box = field.querySelector(ANY);
    const look = function () {
      field.hidden = !choices.includes(choice.value);
      count();
    };
    choice.addEventListener('change', function () {
      look();
      if (field.dataset.emptyWhen === choice.value && box.value === field.dataset.usual) box.value = '';   // what the page filled in is not right now
      else if (field.dataset.emptyWhen && !box.value) box.value = field.dataset.usual;
    });
    look();
  });

  // Enter goes to the next box: a new sample would be saved by it when only half of it is filled in. Ctrl and Enter saves.
  form.addEventListener('keydown', function (event) {
    const all = boxes(), at = all.indexOf(event.target);
    if (event.key !== 'Enter' || event.isComposing || at < 0) return;
    if (event.ctrlKey || event.metaKey) {
      event.preventDefault();
      form.requestSubmit(save);
    } else if (all.length > 1 && event.target.matches('input')) {
      event.preventDefault();
      if (event.target === place) fillIn();   // and nobody has to go through those boxes
      (all.slice(at + 1).find(function (box) {
        return event.target !== place || !filled.some(function (pair) { return pair[0] === box && isStill(pair); });
      }) || save).focus();
    }
  });

  // Before the form is sent: is the site there, and are they still logged in? Else all that they typed would be lost.
  const isReady = function () {
    return fetch(form.dataset.ready, { ...quietly, cache: 'no-store', signal: AbortSignal.timeout(10000) })
      .then(function (answer) {
        if (answer.redirected) return 'login';
        if (answer.status >= 500) return 'answer';
        return answer.ok ? answer.json().then(function (now) { form.elements.csrfmiddlewaretoken.value = now.token; }) : '';
      })
      .catch(function () { return 'answer'; })
      .then(function (missing) {
        bar.querySelector('[data-no-answer]').hidden = missing !== 'answer';
        tellAboutLogin(missing === 'login');
        return !missing;
      });
  };

  // Nobody loses what they typed by a click next to it, or saves the same twice by two clicks. Who is still here some seconds after
  // they pressed Save, stopped that: then all is as it was before.
  let unsaved = 'unsaved' in form.dataset, sent = false, ready = false;
  form.addEventListener('input', function (event) {
    unsaved = true;
    settle(event.target.closest('[data-field]'));
  });
  form.addEventListener('submit', function (event) {
    const unseen = problems().find(function (problem) { return !problem.dataset.seen; }), button = event.submitter;
    if (sent || unseen || !ready) event.preventDefault();
    if (sent) return;
    if (unseen) {
      show(unseen);
    } else if (!ready) {
      sent = true;
      isReady().then(function (yes) {
        sent = false;
        ready = yes;
        if (yes) form.requestSubmit(button);
      });
    } else {
      ready = unsaved = false;
      sent = true;
      setTimeout(function () { unsaved = true; sent = false; }, 5000);
    }
  });
  window.addEventListener('pageshow', function (event) {
    if (event.persisted && sent) {   // back to a page that was saved, as the browser kept it: it has to say what is there now
      unsaved = false;
      location.replace(location.pathname + location.search);
    }
    sent = false;
  });
  window.addEventListener('beforeunload', function (event) {
    if (!unsaved) return;
    event.preventDefault();
    setTimeout(function () { window.dispatchEvent(new Event('pageshow')); }, 0);   // who stays: nothing is loading, and the tab is this one
  });

  // Start at the first question, and in something new at the first field
  if (problems().length) show(problems()[0]);
  else if (form.elements.once) boxes()[0].focus();
})();
