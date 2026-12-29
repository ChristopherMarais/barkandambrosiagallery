// <lab-sample data-url="...">, next to the box with the specimen ID of a beetle (Annotate): what that sample is at the lab, also while
// somebody types. Only in the page for who may browse samples (lab/views.py, samples_of).
(function () {
  const answers = new Map();   // each specimen ID is asked for once

  function ask(url, specimen) {
    if (!answers.has(specimen)) {
      const answer = fetch(url + '?specimen=' + encodeURIComponent(specimen), { headers: { 'X-Silent-Loading': '1' } })
        .then(function (response) { return response.ok && !response.redirected ? response.text() : Promise.reject(); });   // not the login page
      answer.catch(function () { answers.delete(specimen); });
      answers.set(specimen, answer);
    }
    return answers.get(specimen);
  }

  customElements.define('lab-sample', class extends HTMLElement {
    connectedCallback() {
      const box = this.parentElement.querySelector('input');
      let waiting, asked = 0;
      const look = () => {
        const mine = ++asked, specimen = box.value.trim();
        const say = (html) => { if (mine === asked) this.innerHTML = html; };
        if (/^\s*(vial|uffe)/i.test(specimen)) ask(this.dataset.url, specimen).then(say, () => say(''));   // only that can be one
        else say('');
      };
      box.addEventListener('input', function () { clearTimeout(waiting); waiting = setTimeout(look, 300); });
      look();
    }
  });
})();
