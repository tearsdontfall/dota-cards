(() => {
  const ui = Object.fromEntries([...document.querySelectorAll('[id]')].map(element => [element.id, element]));
  const data = globalThis.dotaCards;
  if (!data) {
    ui.term.textContent = 'Каталог не загрузился';
    ui.prompt.textContent = 'Обнови страницу или проверь наличие файла data/training.js.';
    return;
  }

  const decks = [
    { id: 'items', name: 'Предметы', symbol: '◈' },
    { id: 'heroes', name: 'Герои', symbol: '♙' },
    { id: 'abilities', name: 'Способности', symbol: '✦' },
    { id: 'innates', name: 'Врождённые', symbol: '✶' }
  ];
  const order = new Intl.Collator('ru');
  const heroes = Object.entries(data.heroes).sort(([, first], [, second]) => order.compare(first, second));
  const buttons = new Map();
  let selected = decks[0];
  let mode = 'all';
  let queue = [];
  let position = 0;
  let revealed = false;
  let retryCards = [];
  let reviewRound = false;
  let shownIcon;

  ui.patch.textContent = 'Патч ' + data.version;
  ui.patch.href = data.patchUrl;
  ui.patch.hidden = false;
  ui.hero.replaceChildren(new Option('Все герои', ''), ...heroes.map(([id, name]) => new Option(name, id)));
  ui.source.append(data.previousPatch + ' → ' + data.version + ' · ');
  const source = document.createElement('a');
  source.href = data.comparisonUrl;
  source.textContent = 'Сравнение версий';
  ui.source.append(source);

  for (const deck of decks) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'deck';
    const glyph = document.createElement('span');
    glyph.className = 'glyph';
    glyph.setAttribute('aria-hidden', 'true');
    glyph.textContent = deck.symbol;
    const label = document.createElement('span');
    label.textContent = deck.name;
    const count = document.createElement('span');
    count.className = 'count';
    button.append(glyph, label, count);
    button.addEventListener('click', () => {
      selected = deck;
      updateSelection();
    });
    buttons.set(deck.id, { button, count });
    ui.decks.append(button);
  }

  function cardsFor(deck) {
    const cards = data[mode][deck.id] ?? [];
    const hero = ui.hero.value;
    return deck.id === 'items' || !hero ? cards : cards.filter(card => card.hero === hero);
  }

  function updateSelection() {
    ui.filter.hidden = selected.id === 'items';
    ui.source.hidden = mode !== 'patch';
    for (const deck of decks) {
      const { button, count } = buttons.get(deck.id);
      button.setAttribute('aria-pressed', String(deck === selected));
      count.textContent = cardsFor(deck).length;
    }
    start(cardsFor(selected));
  }

  function start(cards, repeat = false) {
    queue = cards;
    position = 0;
    revealed = false;
    retryCards = [];
    reviewRound = repeat;
    render();
  }

  function renderRows(list, rows) {
    list.replaceChildren(...rows.map(([label, value]) => {
      const item = document.createElement('li');
      const name = document.createElement('strong');
      name.textContent = label;
      item.append(name, ' · ' + value);
      return item;
    }));
  }

  function renderDetails(card) {
    const details = revealed && card ? card.details ?? [] : [];
    const more = revealed && card ? card.more ?? [] : [];
    renderRows(ui.details, details);
    renderRows(ui['more-rows'], more);
    ui.details.hidden = !details.length;
    ui.more.hidden = !more.length;
    if (!more.length) ui.more.open = false;
  }

  function renderIcon(url, symbol) {
    ui.symbol.textContent = symbol;
    if (url === shownIcon) return;
    shownIcon = url;
    ui.symbol.hidden = false;
    ui.sigil.replaceChildren(ui.symbol);
    if (!url) return;

    const image = document.createElement('img');
    image.alt = '';
    image.hidden = true;
    image.addEventListener('load', () => {
      if (image.parentNode !== ui.sigil) return;
      image.hidden = false;
      ui.symbol.hidden = true;
    }, { once: true });
    image.addEventListener('error', () => image.remove(), { once: true });
    ui.sigil.append(image);
    image.src = url;
  }

  function render() {
    const card = queue[position];
    const empty = queue.length === 0;
    const complete = !empty && !card;
    ui['session-title'].textContent = reviewRound ? 'Повторение' : selected.name;
    ui.position.textContent = empty ? '' : complete ? queue.length + ' из ' + queue.length
      : 'Карточка ' + (position + 1) + ' из ' + queue.length;
    ui.progress.hidden = empty;
    ui.progress.max = Math.max(queue.length, 1);
    ui.progress.value = position;
    renderIcon(card?.iconUrl, complete ? '✓' : selected.symbol);
    const heroName = selected.id === 'heroes' ? '' : card && data.heroes[card.hero];
    ui.category.textContent = complete ? 'Итог' : [selected.name, heroName].filter(Boolean).join(' · ');
    ui.term.textContent = empty ? 'Карточек нет' : complete ? 'Круг завершён' : card.term;
    if (empty) {
      ui.prompt.textContent = mode === 'patch' ? 'В этой выборке нет изменений патча ' + data.version + '.'
        : 'Выбери другую колоду или героя.';
    } else if (complete) {
      ui.prompt.textContent = 'Знаю — ' + (queue.length - retryCards.length) + ' · Повторить — ' + retryCards.length;
    } else {
      ui.prompt.textContent = revealed ? card.answer : card.question;
    }
    renderDetails(card);
    ui.reveal.hidden = !card || revealed;
    ui.again.hidden = !card || !revealed;
    ui.known.hidden = !card || !revealed;
    ui.restart.hidden = !complete;
    ui.retry.hidden = !complete || !retryCards.length;
    ui.review.hidden = !card;
    ui.review.textContent = 'К повторению · ' + retryCards.length;
  }

  function reveal() {
    revealed = true;
    render();
    ui.again.focus();
  }

  function rate(needsReview) {
    if (needsReview) retryCards.push(queue[position]);
    position++;
    revealed = false;
    render();
    if (!ui.reveal.hidden) ui.reveal.focus();
    else if (!ui.retry.hidden) ui.retry.focus();
    else ui.restart.focus();
  }

  for (const input of [ui['mode-all'], ui['mode-patch']]) {
    input.addEventListener('change', () => {
      if (!input.checked) return;
      mode = input.value;
      updateSelection();
    });
  }
  ui.hero.addEventListener('change', updateSelection);
  ui.reveal.addEventListener('click', reveal);
  ui.again.addEventListener('click', () => rate(true));
  ui.known.addEventListener('click', () => rate(false));
  ui.restart.addEventListener('click', () => { start(cardsFor(selected)); ui.reveal.focus(); });
  ui.retry.addEventListener('click', () => { start(retryCards, true); ui.reveal.focus(); });
  document.addEventListener('keydown', event => {
    if (event.repeat || event.altKey || event.ctrlKey || event.metaKey ||
        event.target.closest('select, input, textarea, [contenteditable], a')) return;
    if (event.code === 'Space' && !ui.reveal.hidden && !event.target.closest('button')) {
      event.preventDefault();
      reveal();
    } else if (event.key === '1' && !ui.again.hidden) {
      rate(true);
    } else if (event.key === '2' && !ui.known.hidden) {
      rate(false);
    }
  });
  updateSelection();
})();
