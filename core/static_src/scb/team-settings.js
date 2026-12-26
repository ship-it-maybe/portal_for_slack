/* Team links can point to a collapsed section or a field inside it. */
document.addEventListener('DOMContentLoaded', () => {
  const reveal = () => {
    const target = document.getElementById(location.hash.slice(1));
    if (!target || !target.closest('.scb-team-settings')) return;
    const section = target.closest('details');
    if (section) section.open = true;
    target.scrollIntoView({ block: 'start' });
    if (target.id === 'timing-example') target.focus({ preventScroll: true });
  };
  window.addEventListener('hashchange', reveal);
  reveal();

  const save = document.getElementById('team-save');
  const active = document.getElementById('id_is_active');
  if (save && save.dataset.draft && active) {
    const updateSave = () => { save.textContent = active.checked ? save.dataset.active : save.dataset.draft; };
    active.addEventListener('change', updateSave);
    updateSave();
  }

  const example = document.getElementById('team-command-example');
  const word = document.getElementById('id_trigger');
  const prefix = document.getElementById('id_trigger_prefix');
  if (!example || !word || !prefix) return;
  const update = () => {
    const trigger = word.value.trim();
    example.textContent = trigger
      ? `${prefix.value || example.dataset.inheritedPrefix}${trigger} ${example.dataset.question}`
      : example.dataset.empty;
  };
  word.addEventListener('input', update);
  prefix.addEventListener('input', update);
  update();
});
