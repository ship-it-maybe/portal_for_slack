const films = document.querySelectorAll('video');

for (const film of films) {
  film.addEventListener('play', () => {
    for (const other of films) {
      if (other !== film) other.pause();
    }
  });
  film.addEventListener('error', () => {
    const info = film.closest('figure').querySelector('details');
    info.open = true;
    info.querySelector('summary').textContent = 'Video unavailable. Read the walkthrough';
  });
}

const watch = document.querySelector('[data-play]');
watch.addEventListener('click', event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
  event.preventDefault();
  const film = document.getElementById(watch.dataset.play);
  film.focus({preventScroll:true});
  film.scrollIntoView({block:'center'});
  film.play().catch(() => {
    film.closest('figure').querySelector('details').open = true;
  });
});

const copy = document.getElementById('copy');
const code = document.getElementById('commands');
const message = document.getElementById('message');
copy.hidden = false;
let reset;
copy.addEventListener('click', async () => {
  clearTimeout(reset);
  try {
    await navigator.clipboard.writeText(code.textContent);
    message.textContent = copy.textContent = 'Commands copied';
  } catch {
    const range = document.createRange();
    range.selectNodeContents(code);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    message.textContent = copy.textContent = 'Text selected. Use Copy';
  }
  reset = setTimeout(() => {
    copy.textContent = 'Copy commands';
    message.textContent = '';
  }, 3200);
});

