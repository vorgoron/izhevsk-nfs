// Гараж — он же автосалон: машины лентой внизу, справа — панель выбранной машины: характеристики, вкладки «Вид»
// (цвет, детали у машин с options) и «Тюнинг» (улучшения, shop.js). Камера облетает машину в свободной части экрана
// (main.js, frame()). В начале есть только базовая машина; любую другую можно выбрать и посмотреть. Ничего не
// покупается сразу: машина, улучшения, платные покрытия (paints.js) и детали (цена — третье число варианта в vehicles.js) кладутся в корзину,
// а оплачиваются вместе кнопкой «Купить» в корзине. Цвета бесплатные. Улучшения — для своей машины или той, что
// в корзине. Не купил и уехал — возвращаешься на ту машину, на которой заехал, с купленными деталями; корзина
// с машинами и улучшениями остаётся до следующего захода (пока открыта игра).
import { MODELS, DEFAULT_MODEL, pickOptions, shownOptions, RIDE_HANDLING, FACTORY_COLORS } from './vehicles.js';
import { formatMoney } from './money.js';
import { upgradesFor, carKey, carPrice, ownsCar, upKey, upLevel, tuned } from './shop.js';
import { PAINTS, paintOf, paintKey } from './paints.js';

const STORE = 'vehicle';
const MAX = { kmh: 230, accel: 1.8, grip: 1.35 }; // шкалы характеристик — с запасом на улучшения Весты

export function loadChoice() {
  try {
    const v = JSON.parse(localStorage.getItem(STORE));
    if (v && MODELS[v.model]) {
      return { model: v.model, color: v.color || MODELS[v.model].colors[0], options: pickOptions(MODELS[v.model], v.options || {}), saved: true };
    }
  } catch {}
  return defaultChoice();
}

// Стартовая машина со штатными деталями.
export const defaultChoice = () => ({ model: DEFAULT_MODEL, color: MODELS[DEFAULT_MODEL].colors[0], options: pickOptions(MODELS[DEFAULT_MODEL]), saved: false });

// Вид каждой своей машины (цвет и детали) — чтобы, пересев на другую и вернувшись, не терять тюнинг: купленное
// остаётся в кошельке, а выбор раньше сбрасывался на штатный.
const LOOKS = 'garageLooks';
function loadLooks() {
  try { return JSON.parse(localStorage.getItem(LOOKS)) || {}; } catch { return {}; }
}

function save(choice, looks) {
  try { localStorage.setItem(STORE, JSON.stringify({ model: choice.model, color: choice.color, options: choice.options })); } catch {}
  if (!looks) return;
  looks[choice.model] = { color: choice.color, options: { ...choice.options } };
  try { localStorage.setItem(LOOKS, JSON.stringify(looks)); } catch {}
}

// Ключ купленной детали в кошельке.
export const optionKey = (model, slot, v) => `${model}:${slot}:${v}`;

export function garageOptions(wallet, spec, options) {
  const picked = pickOptions(spec, options);
  for (const slot of spec.options) {
    if (slot.unlock && !wallet?.owns(slot.unlock)) picked[slot.key] = slot.variants[0][0];
  }
  return picked;
}

export class Garage {
  // onChange(model, color, options) — сразу при выборе (меняем машину на глазах); onClose(changed);
  // onUpgrade() — куплено улучшение (пересчитать характеристики); onGear(garage) — поменялось, что показать на
  // машине (gear(): в гараже — с корзиной). wallet — кошелёк (money.js): покупки и оплата.
  constructor(choice, { onChange, onClose, onUpgrade, onGear, wallet }) {
    this.choice = { ...choice };
    this.looks = loadLooks();
    this.wallet = wallet;
    this.onChange = onChange;
    this.onClose = onClose;
    this.onUpgrade = onUpgrade;
    this.onGear = onGear;
    this.isOpen = false;
    this.tab = 'look';
    this.keys = Object.keys(MODELS);
    this.cart = new Map(); // ключ в кошельке → { price, why, model } — машины и улучшения; детали — из выбора (#due)

    const el = (this.el = document.createElement('div'));
    el.id = 'garage';
    el.innerHTML = `<div class="side">
        <h2>Автосалон <b class="money"></b></h2>
        <div class="info"></div>
        <div class="tabs"><button data-tab="look">Вид</button><button data-tab="tune">Тюнинг</button></div>
        <div class="pane" data-pane="look"><div class="colors"></div><div class="paints-head"></div><div class="colors paints"></div><div class="opts"></div></div>
        <div class="pane" data-pane="tune"><div class="ups"></div></div>
        <div class="cart" hidden><div class="cart-head"></div><div class="cart-list"></div><button class="buy"></button></div>
        <div class="actions"><button class="go"></button><button class="back">К своей</button></div>
        <div class="hint">←→ машина · ↑↓ цвет · <kbd>Enter</kbd> в корзину / поехать · <kbd>G</kbd> выйти</div>
      </div>
      <div class="car-picker">
        <button type="button" class="car-step" data-step="-1" aria-label="Предыдущая машина" title="Предыдущая машина">‹</button>
        <div class="strip"></div>
        <button type="button" class="car-step" data-step="1" aria-label="Следующая машина" title="Следующая машина">›</button>
      </div>`;
    document.body.append(el);
    const strip = el.querySelector('.strip');
    for (const key of this.keys) {
      const m = MODELS[key];
      const card = document.createElement('button');
      card.className = 'card';
      card.dataset.key = key;
      card.innerHTML = `<i class="dot" style="background:${m.colors[0]}"></i><b>${m.name}</b><small>${m.years}</small><em class="price"></em>`;
      card.addEventListener('click', () => this.#pickCar(key));
      strip.append(card);
    }
    for (const button of el.querySelectorAll('.car-step')) {
      button.addEventListener('click', () => this.#stepCar(Number(button.dataset.step)));
    }
    for (const b of el.querySelectorAll('[data-tab]')) b.addEventListener('click', () => { this.tab = b.dataset.tab; this.#render(); });
    el.querySelector('.go').addEventListener('click', () => this.#go());
    el.querySelector('.buy').addEventListener('click', () => this.#buy());
    el.querySelector('.back').addEventListener('click', () => this.#pick(this.paid.model, this.paid.color, this.paid.options));
    addEventListener('keydown', (e) => {
      if (!this.isOpen) return;
      const colors = [...MODELS[this.choice.model].colors, ...PAINTS.map((p) => p.key)];
      const ci = Math.max(0, colors.indexOf(this.choice.color));
      if (e.code === 'ArrowLeft' || e.code === 'ArrowRight') {
        this.#stepCar(e.code === 'ArrowRight' ? 1 : -1);
      } else if (e.code === 'ArrowDown' || e.code === 'ArrowUp') {
        this.#pick(this.choice.model, colors[(ci + (e.code === 'ArrowDown' ? 1 : -1) + colors.length) % colors.length]);
      } else if (e.code === 'Enter') {
        if (e.target.closest?.('.car-step')) return; // браузер сам нажмёт кнопку в фокусе
        this.#go();
      } else if (e.code === 'Escape') {
        this.close();
      } else return;
      e.preventDefault();
    });
    this.#render();
  }

  // Свободная часть экрана под машину (для камеры, main.js): ширина панели справа и высота ленты снизу, px.
  frame() {
    return { right: this.el.querySelector('.side').offsetWidth, bottom: this.el.querySelector('.strip').offsetHeight };
  }

  #stepCar(direction) {
    const index = this.keys.indexOf(this.choice.model);
    this.#pickCar(this.keys[(index + direction + this.keys.length) % this.keys.length]);
  }

  // Другая машина из ленты: своя — с её цветом и деталями, как оставили (looks), чужая — штатная.
  #pickCar(model) {
    const look = this.wallet && ownsCar(this.wallet, model) && this.looks[model];
    if (look) this.#pick(model, look.color, look.options);
    else this.#pick(model, MODELS[model].colors[0], {});
  }

  // options — только для той же машины; у другой — детали по умолчанию.
  #pick(model, color, options = model === this.choice.model ? this.choice.options : {}) {
    options = garageOptions(this.wallet, MODELS[model], options);
    const same = model === this.choice.model && color === this.choice.color && JSON.stringify(options) === JSON.stringify(this.choice.options);
    if (same) return;
    this.choice = { model, color, options };
    this.changed = true;
    this.#render();
    this.onChange(model, color, options);
  }

  // Тюнинг выбранной машины для вида: купленный и лежащий в корзине (уровни, как в tuned()).
  gear() { return this.wallet ? tuned(this.#view(), this.choice.model) : {}; }

  // Куплено или лежит в корзине — для предпросмотра улучшений и характеристик.
  #has(key) { return this.wallet.owns(key) || this.cart.has(key); }
  #view() { return { owns: (key) => this.#has(key) }; }

  // Главная кнопка: чужая машина — в корзину, своя — поехать.
  #go() {
    const model = this.choice.model;
    if (!this.wallet || ownsCar(this.wallet, model)) return this.close();
    if (this.cart.has(carKey(model))) return;
    this.cart.set(carKey(model), { price: carPrice(model), why: MODELS[model].name, model, car: true });
    this.#render();
  }

  // Убрать из корзины: машину — вместе с её улучшениями, уровень улучшения — вместе со следующими,
  // деталь — вернуть купленную (или штатную), покрытие — цвет, с которым заехали.
  #remove(key) {
    const item = this.cart.get(key);
    if (item) {
      for (const [k, it] of this.cart) {
        if (it.model === item.model && (item.car || (it.up === item.up && it.level >= item.level))) this.cart.delete(k);
      }
      return this.#render();
    }
    if (paintOf(this.choice.color) && key === paintKey(this.choice.model, this.choice.color)) return this.#pick(this.choice.model, this.#paidColor());
    const slot = (MODELS[this.choice.model].options ?? []).find((o) => optionKey(this.choice.model, o.key, this.choice.options[o.key]) === key);
    if (slot) this.#pick(this.choice.model, this.choice.color, { ...this.choice.options, [slot.key]: this.#paidOption(slot) });
  }

  // Цвет, с которым заехали (если машина та же), иначе первый обычный.
  #paidColor() {
    return this.#paidLook()?.color ?? MODELS[this.choice.model].colors[0];
  }

  // Что было на этой детали до захода (если машина та же), иначе штатный вариант.
  #paidOption(slot) {
    return this.#paidLook()?.options[slot.key] ?? slot.variants[0][0];
  }

  // Оплаченный вид выбранной машины: с которым заехали или, у другой своей, — как её оставили.
  #paidLook() {
    if (this.paid?.model === this.choice.model) return this.paid;
    return this.wallet && ownsCar(this.wallet, this.choice.model) ? this.looks[this.choice.model] : null;
  }

  // Всё, что в корзине: машины и улучшения (кроме уже купленных — могли приехать из аккаунта) + выбранные детали.
  #items() {
    for (const k of this.cart.keys()) if (this.wallet.owns(k)) this.cart.delete(k);
    return [...[...this.cart].map(([key, it]) => ({ key, ...it })), ...this.#due().keys.filter(([key]) => key !== carKey(this.choice.model)).map(([key, price, why]) => ({ key, price, why, model: this.choice.model }))];
  }

  // «Купить» в корзине: всё сразу — или ничего, если не хватает денег. Машины лежат в корзине раньше своих улучшений.
  #buy() {
    const items = this.#items(), sum = items.reduce((a, it) => a + it.price, 0);
    if (!items.length || !this.wallet.can(sum)) return;
    for (const it of items) this.wallet.buy(it.key, it.price, it.why);
    this.cart.clear();
    if (ownsCar(this.wallet, this.choice.model)) {
      this.paid = { model: this.choice.model, color: this.choice.color, options: { ...this.choice.options } };
      if (items.some((it) => it.car && it.model === this.choice.model)) this.tab = 'tune'; // купил машину — к улучшениям
    }
    this.#render();
    this.onUpgrade?.();
  }

  #render() {
    const model = this.choice.model, spec = MODELS[model], own = !this.wallet || ownsCar(this.wallet, model);
    for (const c of this.el.querySelectorAll('.card')) {
      const on = c.dataset.key === model;
      c.classList.toggle('on', on);
      if (on && this.isOpen) c.scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'smooth' });
      const k = c.dataset.key, mine = !this.wallet || ownsCar(this.wallet, k);
      c.querySelector('.price').textContent = !carPrice(k) ? 'стартовая' : mine ? 'своя' : `${formatMoney(carPrice(k))}${this.cart.has(carKey(k)) ? ' · в корзине' : ''}`;
      c.classList.toggle('own', mine);
    }
    // Характеристики: штатные — жёлтым, прибавка от улучшений — зелёным, от улучшений в корзине — голубым.
    // Справа — цифра с корзиной: км/ч и секунды до 100.
    const base = tuned(null, model), t = this.wallet ? tuned(this.wallet, model) : { ...base }, c = this.wallet ? tuned(this.#view(), model) : { ...t };
    // Посадка (деталь «Подвеска») меняет сцепление: выбранная — в корзине, купленная — к улучшениям.
    const ride = pickOptions(spec, this.choice.options).ride, rideGrip = RIDE_HANDLING[ride]?.[2] ?? 1;
    c.grip *= rideGrip;
    if (!this.wallet || ride === 'stock' || this.wallet.owns(optionKey(model, 'ride', ride))) t.grip *= rideGrip;
    const pct = (x, max) => `${Math.min(100, Math.round(x / max * 100))}%`;
    const num = { kmh: `${Math.round(c.kmh)} км/ч`, accel: `${c.t100.toFixed(1).replace('.', ',')} с` };
    const bar = (label, k, max) => `<div class="stat"><span>${label}</span><i style="--v:${pct(base[k], max)};--u:${pct(t[k], max)};--c:${pct(c[k], max)}"></i><b>${num[k] ?? ''}</b></div>`;
    this.el.querySelector('.info').innerHTML = `<b>${spec.name}</b> <small>${spec.years}</small>
      <em class="${own ? 'own' : ''}">${!carPrice(model) ? 'стартовая' : own ? 'своя' : `${this.cart.has(carKey(model)) ? 'в корзине · ' : ''}${formatMoney(carPrice(model))}`}</em>
      <p>${spec.about}</p>${spec.credit ? `<p class="credit">${spec.credit}</p>` : ''}
      ${bar('скорость', 'kmh', MAX.kmh)}${bar('разгон', 'accel', MAX.accel)}${bar('сцепление', 'grip', MAX.grip)}
      <div class="sys">${c.nitro ? `<span class="${t.nitro ? '' : 'in-cart'}">нитро</span>` : ''}${c.hopper ? `<span class="${t.hopper ? '' : 'in-cart'}">«Кузнечик»</span>` : ''}</div>`;
    for (const b of this.el.querySelectorAll('[data-tab]')) b.classList.toggle('on', b.dataset.tab === this.tab);
    for (const p of this.el.querySelectorAll('[data-pane]')) p.hidden = p.dataset.pane !== this.tab;
    // Цвета: обычные — бесплатно, ниже — покрытия (некупленные — со значком ₽, название и цена — строкой над ними).
    const [box, pbox] = this.el.querySelectorAll('.colors');
    box.innerHTML = pbox.innerHTML = '';
    for (const color of spec.colors) {
      const b = document.createElement('button');
      b.style.background = color;
      b.title = FACTORY_COLORS[color] || color;
      b.setAttribute('aria-label', b.title);
      b.classList.toggle('on', color === this.choice.color);
      b.addEventListener('click', () => this.#pick(model, color));
      box.append(b);
    }
    for (const p of PAINTS) {
      const b = document.createElement('button');
      const mine = this.wallet?.owns(paintKey(model, p.key));
      b.style.background = p.swatch;
      b.title = mine ? p.name : `${p.name} — ${formatMoney(p.price)}`;
      b.classList.toggle('on', p.key === this.choice.color);
      b.classList.toggle('paid', !mine);
      b.addEventListener('click', () => this.#pick(model, p.key));
      pbox.append(b);
    }
    const cur = paintOf(this.choice.color), mineCur = cur && this.wallet?.owns(paintKey(model, cur.key));
    this.el.querySelector('.paints-head').innerHTML = cur
      ? `Покрытие: <b>${cur.name}</b> ${mineCur ? '' : `<em>${formatMoney(cur.price)}</em>`}`
      : 'Покрытия — металлик, перламутр, хамелеон, плёнки';
    const opts = this.el.querySelector('.opts');
    opts.innerHTML = '';
    for (const slot of shownOptions(spec)) {
      if (slot.unlock && !this.wallet?.owns(slot.unlock)) continue;
      const row = document.createElement('div');
      row.className = 'opt';
      row.innerHTML = `<span>${slot.name}</span>`;
      for (const [v, label, price] of slot.variants) {
        const b = document.createElement('button');
        const mine = !price || this.wallet?.owns(optionKey(model, slot.key, v));
        b.innerHTML = mine ? label : `${label} <small>${formatMoney(price)}</small>`;
        b.classList.toggle('on', this.choice.options[slot.key] === v);
        b.addEventListener('click', () => this.#pick(model, this.choice.color, { ...this.choice.options, [slot.key]: v }));
        row.append(b);
      }
      opts.append(row);
    }
    this.#renderUps();
    this.#renderCart();
    if (this.wallet) this.el.querySelector('.money').textContent = formatMoney(this.wallet.balance);
    // Кнопки: чужая машина — «В корзину» и «К своей», своя — «Поехать».
    const foreign = !own, inCart = foreign && this.cart.has(carKey(model));
    const go = this.el.querySelector('.go');
    go.innerHTML = !foreign ? 'Поехать' : inCart ? 'В корзине' : `В корзину · ${formatMoney(carPrice(model))}`;
    go.classList.toggle('poor', inCart);
    this.el.querySelector('.back').hidden = !foreign;
    this.onGear?.(this);
  }

  // Корзина: строки с ценой и крестиком, итог и «Купить» (не хватает денег — сколько).
  #renderCart() {
    const box = this.el.querySelector('.cart'), items = this.wallet ? this.#items() : [];
    box.hidden = !items.length;
    if (!items.length) return;
    const sum = items.reduce((a, it) => a + it.price, 0), poor = sum - Math.max(0, this.wallet.balance);
    box.querySelector('.cart-head').textContent = `Корзина · ${items.length}`;
    const list = box.querySelector('.cart-list');
    list.innerHTML = '';
    for (const it of items) {
      const row = document.createElement('div');
      const label = it.model !== this.choice.model && !it.car ? `${it.why} · ${MODELS[it.model].name}` : it.why;
      row.innerHTML = `<span></span><b>${formatMoney(it.price)}</b><button title="Убрать из корзины">✕</button>`;
      row.querySelector('span').textContent = label;
      row.querySelector('button').addEventListener('click', () => this.#remove(it.key));
      list.append(row);
    }
    const buy = box.querySelector('.buy');
    buy.textContent = poor > 0 ? `Не хватает ${formatMoney(poor)}` : `Купить за ${formatMoney(sum)}`;
    buy.classList.toggle('poor', poor > 0);
  }

  // Улучшения: по строке на каждое — купленные уровни, уровни в корзине (нажал — убрать), следующий с ценой
  // (нажал — в корзину), дальше — закрыты.
  #renderUps() {
    const box = this.el.querySelector('.ups');
    box.innerHTML = '';
    if (!this.wallet) return;
    const model = this.choice.model, own = ownsCar(this.wallet, model) || this.cart.has(carKey(model));
    const sum = this.#items().reduce((a, it) => a + it.price, 0);
    if (!own) {
      const head = document.createElement('div');
      head.className = 'ups-head';
      head.textContent = 'Улучшения ставятся на свою машину — сначала положите её в корзину';
      box.append(head);
    }
    for (const up of upgradesFor(model)) {
      const lv = upLevel(this.wallet, model, up.key), lc = upLevel(this.#view(), model, up.key);
      const row = document.createElement('div');
      row.className = 'opt';
      row.innerHTML = `<span>${up.name}</span>`;
      up.levels.forEach(([label, price, about], i) => {
        const b = document.createElement('button');
        b.title = about;
        const key = upKey(model, up.key, i + 1);
        if (i < lv) { b.textContent = label; b.classList.add('on'); }
        else if (i < lc) {
          b.innerHTML = `${label} <small>в корзине</small>`;
          b.classList.add('in-cart');
          b.addEventListener('click', () => this.#remove(key));
        } else {
          b.innerHTML = `${label} <small>${formatMoney(price)}</small>`;
          const next = i === lc && own;
          b.disabled = !next;
          b.classList.toggle('poor', next && !this.wallet.can(sum + price));
          b.addEventListener('click', () => {
            this.cart.set(key, { price, why: `${up.name}: ${label}`, model, up: up.key, level: i + 1 });
            this.#render();
          });
        }
        row.append(b);
      });
      const note = document.createElement('small');
      note.className = 'about';
      note.textContent = lc === up.levels.length ? up.levels[lc - 1][2] : `${lc ? 'дальше: ' : ''}${up.levels[lc][2]}`;
      row.append(note);
      box.append(row);
    }
  }

  // Выбранные, но не купленные машина, покрытие и детали: { sum, keys: [ключ, цена, подпись], car }.
  #due() {
    const out = { sum: 0, keys: [], car: false };
    if (!this.wallet) return out;
    const spec = MODELS[this.choice.model];
    if (!ownsCar(this.wallet, this.choice.model)) {
      out.car = true;
      out.sum += carPrice(this.choice.model);
      out.keys.push([carKey(this.choice.model), carPrice(this.choice.model)]);
    }
    const paint = paintOf(this.choice.color), pk = paint && paintKey(this.choice.model, paint.key);
    if (paint && !this.wallet.owns(pk)) { out.sum += paint.price; out.keys.push([pk, paint.price, `Покрытие: ${paint.name}`]); }
    for (const slot of shownOptions(spec)) {
      const [v, label, price] = slot.variants.find(([x]) => x === this.choice.options[slot.key]) ?? [];
      const key = optionKey(this.choice.model, slot.key, v);
      if (price && !this.wallet.owns(key)) { out.sum += price; out.keys.push([key, price, `${slot.name}: ${label}`]); }
    }
    return out;
  }

  // При выезде: не купленная машина — вернуть ту, на которой заехали; не купленные покрытие и детали — вернуть
  // цвет, с которым заехали, и купленные (или штатные) детали. Корзина с машинами и улучшениями остаётся.
  #settle() {
    const due = this.#due();
    if (!due.sum) return;
    if (due.car) return this.#pick(this.paid.model, this.paid.color, this.paid.options);
    const options = { ...this.choice.options }, owes = (k) => due.keys.some(([d]) => d === k);
    for (const slot of MODELS[this.choice.model].options ?? []) {
      if (owes(optionKey(this.choice.model, slot.key, options[slot.key]))) options[slot.key] = this.#paidOption(slot);
    }
    const color = owes(paintKey(this.choice.model, this.choice.color)) ? this.#paidColor() : this.choice.color;
    this.#pick(this.choice.model, color, options);
  }

  open() {
    if (this.isOpen) return;
    this.isOpen = true;
    this.changed = false;
    this.paid = { model: this.choice.model, color: this.choice.color, options: { ...this.choice.options } }; // с чем заехали — всё оплачено
    this.looks[this.paid.model] = { color: this.paid.color, options: { ...this.paid.options } };
    this.el.classList.add('open');
    document.body.classList.add('in-garage');
    this.#render();
  }

  close() {
    if (!this.isOpen) return;
    this.#settle();
    this.isOpen = false;
    this.onGear?.(this); // на машине — только купленное
    this.el.classList.remove('open');
    document.body.classList.remove('in-garage');
    save(this.choice, this.looks);
    this.onClose(this.changed);
  }

  toggle() { this.isOpen ? this.close() : this.open(); }

  // Выбор извне (из аккаунта, account.js): запомнить и показать; машину на сцене меняет вызывающий.
  set({ model, color, options }) {
    if (!MODELS[model]) return false;
    this.choice = { model, color: color || MODELS[model].colors[0], options: garageOptions(this.wallet, MODELS[model], options || {}) };
    save(this.choice, this.looks);
    this.#render();
    return true;
  }
}
