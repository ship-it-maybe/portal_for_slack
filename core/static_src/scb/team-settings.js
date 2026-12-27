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

  const timing = document.getElementById('timing-example');
  if (timing) {
    const timingFields = ['duty_tz', 'resolution_workflow', 'sla_normal_hours', 'sla_urgent_hours',
      'work_day_start', 'work_day_end', 'skip_weekends', 'auto_close_hours',
      'auto_close_clarify_hours', 'auto_close_unanswered', 'preview_start', 'preview_urgency'];
    timingFields.forEach(name => {
      const field = document.getElementById(`id_${name}`);
      if (!field) return;
      field.addEventListener('input', () => { timing.hidden = true; });
      field.addEventListener('change', () => { timing.hidden = true; });
    });
  }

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
