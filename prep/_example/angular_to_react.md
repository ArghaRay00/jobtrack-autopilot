# Angular → React crash course

**Audience**: a backend/Angular dev about to take a React-heavy MCQ + coding test. Calibrated for ~55 min, 18 Qs across 6 sections (Mettl-style).

**The one mental flip you must internalize**: React re-runs the **entire component function** on every render. Angular runs change detection on bindings. Everything in React follows from this.

---

## 1. Mental model mapping

| Angular concept | React equivalent |
|---|---|
| `@Component` class with template | Function that returns JSX |
| `@Input() x: string` | `function Foo({ x }) { ... }` (destructured prop) |
| `@Output() onX = new EventEmitter()` | `function Foo({ onX })` — pass callback as prop |
| `[(ngModel)]="x"` | `value={x}` + `onChange={e => setX(e.target.value)}` |
| `*ngIf="cond"` | `{cond && <div>...</div>}` or `{cond ? <A/> : <B/>}` |
| `*ngFor="let item of items"` | `{items.map(item => <Row key={item.id} item={item}/>)}` |
| `[ngClass]="{active: x}"` | `className={x ? 'active' : ''}` (or use `clsx`) |
| `[ngStyle]="{color: 'red'}"` | `style={{ color: 'red' }}` (object, camelCase) |
| `ngOnInit` | `useEffect(() => { ... }, [])` |
| `ngOnDestroy` | Return cleanup fn from useEffect: `useEffect(() => { ...; return () => cleanup() }, [])` |
| `ngOnChanges` | `useEffect(() => { ... }, [dep])` — runs when dep changes |
| `@ViewChild('el')` | `const ref = useRef(); <div ref={ref}/>` — access `ref.current` |
| Pipe (e.g. `| uppercase`) | Regular JS call: `{value.toUpperCase()}` |
| Service + DI | Custom hook + `useContext` |
| RxJS Observable | `useState` + `useEffect` (or react-query for async) |
| EventEmitter | Callback prop |
| Router | React Router (`<Link to>`, `useNavigate`) |
| Reactive Forms | useState object + onChange handlers |
| `HttpClient.get()` | `fetch(url).then(r => r.json())` or axios |
| `NgModule` / providers | No equivalent — just `import { x } from '...'` |
| Change detection (NgZone) | Automatic: any setState call re-renders |

---

## 2. JSX syntax (cheat)

```jsx
// It's JavaScript. Anything in {} is JS expression.
function Hello({ name, age = 18 }) {
  return (
    <div className="greet" onClick={() => console.log('hi')}>
      <h1>Hello {name}!</h1>
      {age >= 18 && <p>adult</p>}
      {age >= 18 ? <p>adult</p> : <p>kid</p>}
      <input value={name} onChange={e => console.log(e.target.value)} />
    </div>
  );
}
```

**Gotchas**:
- `className` NOT `class` (reserved word in JS)
- `htmlFor` NOT `for`
- Events are camelCase: `onClick`, `onChange`, `onSubmit`
- Style is an object: `style={{ color: 'red', fontSize: 14 }}` (two braces: one for JSX-expr, one for JS object)
- Boolean attributes: `<input disabled />` or `<input disabled={true} />`
- Must have single root element OR fragment: `<>...</>` or `<React.Fragment>...</>`
- Comments inside JSX: `{/* comment */}`
- Self-closing tags required: `<img />`, `<br />`

---

## 3. Hooks — the only 3 you MUST know

### `useState` (like Angular component state)

```jsx
const [count, setCount] = useState(0);
// setCount(5) — replaces (doesn't merge like Angular!)
// setCount(prev => prev + 1) — functional update, safe in async callbacks

const [user, setUser] = useState({ name: '', age: 0 });
setUser({ ...user, name: 'Alex' });   // MUST spread — setter replaces!
```

**Key rules**:
- Setter **replaces**, does not merge (React differs from Angular patchValue)
- Calling setter triggers re-render of entire component fn
- Use functional updater when new state depends on old

### `useEffect` (like ngOnInit/ngOnDestroy/ngOnChanges combined)

```jsx
// Runs once on mount (ngOnInit)
useEffect(() => {
  console.log('mounted');
}, []);  // empty deps = run once

// Runs on mount + whenever `id` changes (ngOnChanges for id)
useEffect(() => {
  fetchUser(id);
}, [id]);

// Runs on every render (rarely what you want — usually a bug)
useEffect(() => {
  console.log('every render');
});  // no deps array

// Cleanup (ngOnDestroy)
useEffect(() => {
  const timer = setInterval(() => tick(), 1000);
  return () => clearInterval(timer);  // cleanup runs on unmount + before next effect
}, []);
```

**Common traps**:
- **Missing deps** → stale closure. Rule: add every value used inside effect to deps.
- **Infinite loop**: calling setState in effect without proper deps
- **Race condition in fetch**:
```jsx
useEffect(() => {
  let cancelled = false;
  fetch('/api').then(r => r.json()).then(d => { if (!cancelled) setData(d); });
  return () => { cancelled = true; };
}, [id]);
```

### `useRef` (like @ViewChild + mutable "this" property)

```jsx
// DOM ref (like @ViewChild)
const inputRef = useRef(null);
<input ref={inputRef} />
inputRef.current.focus();

// Mutable value that doesn't cause re-render (like a regular class property)
const renderCount = useRef(0);
renderCount.current++;  // doesn't re-render
```

**Rule**: mutating `.current` does NOT trigger re-render. For value that triggers re-render, use `useState`.

---

## 4. Hooks you might see but lower priority

### `useMemo` / `useCallback`

```jsx
const expensive = useMemo(() => heavyCalc(a, b), [a, b]);
const stableFn = useCallback((x) => doThing(x), []);
```

**When to use**: only if (a) the value is genuinely expensive to compute, OR (b) it's being passed to a `React.memo()`-wrapped child that needs referential equality. Most MCQs test whether you know the *signature* and *when it DOESN'T help*.

### `useContext` (like Angular service, shared state)

```jsx
const ThemeContext = React.createContext('light');

// Provider (somewhere high in tree)
<ThemeContext.Provider value="dark">
  <App />
</ThemeContext.Provider>

// Consumer
function Button() {
  const theme = useContext(ThemeContext);
  return <button className={theme}>click</button>;
}
```

### `useReducer` (like NgRx in miniature)

```jsx
const [state, dispatch] = useReducer(reducer, initialState);
dispatch({ type: 'INCREMENT' });
```

Pattern when state transitions are complex or you have multiple related pieces.

---

## 5. The 3 hook rules (Mettl LOVES this)

1. Only call hooks at the **top level** (no `if`, `for`, nested functions)
2. Only call hooks from **React function components** or **other custom hooks**
3. Custom hook names **MUST** start with `use` (enforced by lint)

**Why**: React tracks hooks by call order. Conditional hooks break the order and crash.

---

## 6. Component patterns

### Props
```jsx
function Button({ label, onClick, disabled = false }) {
  return <button disabled={disabled} onClick={onClick}>{label}</button>;
}
<Button label="Save" onClick={handleSave} disabled={saving} />
```

### Children
```jsx
function Card({ children, title }) {
  return <div><h3>{title}</h3>{children}</div>;
}
<Card title="Profile"><p>Hello</p></Card>
```

### Conditional rendering
```jsx
{loading && <Spinner />}                   // render if truthy
{loading ? <Spinner /> : <Content />}      // either/or
{items.length > 0 ? <List /> : <Empty />}
```

### Lists (⚠ keys)
```jsx
{items.map(item => <Row key={item.id} item={item} />)}
// NEVER key={index} if list reorders — use stable ID
```

### Controlled input
```jsx
const [val, setVal] = useState('');
<input value={val} onChange={e => setVal(e.target.value)} />
```

### Form with multiple fields
```jsx
const [form, setForm] = useState({ name: '', email: '' });
const update = (field) => (e) => setForm(f => ({ ...f, [field]: e.target.value }));
return (
  <form onSubmit={e => { e.preventDefault(); submit(form); }}>
    <input value={form.name} onChange={update('name')} />
    <input value={form.email} onChange={update('email')} />
    <button>Submit</button>
  </form>
);
```

---

## 7. Quick coding templates — memorize these shapes

### T1. Counter (simplest hook question)
```jsx
function Counter() {
  const [count, setCount] = useState(0);
  return (
    <div>
      <p>{count}</p>
      <button onClick={() => setCount(c => c + 1)}>+</button>
      <button onClick={() => setCount(c => c - 1)}>-</button>
      <button onClick={() => setCount(0)}>reset</button>
    </div>
  );
}
```

### T2. Todo list (classic)
```jsx
function TodoList() {
  const [todos, setTodos] = useState([]);
  const [text, setText] = useState('');
  const add = () => {
    if (!text.trim()) return;
    setTodos(t => [...t, { id: Date.now(), text, done: false }]);
    setText('');
  };
  const toggle = (id) => setTodos(t => t.map(x => x.id === id ? { ...x, done: !x.done } : x));
  const remove = (id) => setTodos(t => t.filter(x => x.id !== id));
  return (
    <div>
      <input value={text} onChange={e => setText(e.target.value)} />
      <button onClick={add}>Add</button>
      <ul>
        {todos.map(t => (
          <li key={t.id}>
            <input type="checkbox" checked={t.done} onChange={() => toggle(t.id)} />
            <span style={{ textDecoration: t.done ? 'line-through' : 'none' }}>{t.text}</span>
            <button onClick={() => remove(t.id)}>×</button>
          </li>
        ))}
      </ul>
    </div>
  );
}
```

### T3. Fetch on mount
```jsx
function UserList() {
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancelled = false;
    fetch('/api/users')
      .then(r => r.json())
      .then(data => { if (!cancelled) { setUsers(data); setLoading(false); } });
    return () => { cancelled = true; };
  }, []);
  if (loading) return <p>Loading...</p>;
  return <ul>{users.map(u => <li key={u.id}>{u.name}</li>)}</ul>;
}
```

### T4. Search/filter
```jsx
function SearchList({ items }) {
  const [q, setQ] = useState('');
  const filtered = items.filter(x => x.name.toLowerCase().includes(q.toLowerCase()));
  return (
    <div>
      <input value={q} onChange={e => setQ(e.target.value)} placeholder="Search..." />
      <ul>{filtered.map(x => <li key={x.id}>{x.name}</li>)}</ul>
    </div>
  );
}
```

### T5. Custom hook — `useToggle`
```jsx
function useToggle(initial = false) {
  const [value, setValue] = useState(initial);
  const toggle = () => setValue(v => !v);
  return [value, toggle];
}

// Usage
const [open, toggleOpen] = useToggle();
<button onClick={toggleOpen}>{open ? 'Close' : 'Open'}</button>
```

### T6. Parent-child callback
```jsx
function Parent() {
  const [msg, setMsg] = useState('');
  return <Child onSend={(text) => setMsg(text)} />;
}
function Child({ onSend }) {
  const [text, setText] = useState('');
  return (
    <div>
      <input value={text} onChange={e => setText(e.target.value)} />
      <button onClick={() => { onSend(text); setText(''); }}>Send</button>
    </div>
  );
}
```

---

## 8. Typical MCQ traps (memorize answers)

**Q**: What triggers re-render?
**A**: State change (setState), props change, context value change, or parent re-render (unless wrapped in React.memo with stable props).

**Q**: Why are array indices bad keys?
**A**: If list reorders or items inserted/deleted, React reuses wrong DOM nodes → bugs with inputs, focus, animations.

**Q**: What's wrong with `setCount(count + 1); setCount(count + 1);` in same event?
**A**: Both use same stale `count`. Net effect: +1, not +2. Fix: `setCount(c => c + 1)` twice.

**Q**: useEffect runs before or after paint?
**A**: After paint (default). `useLayoutEffect` runs before paint (rarely needed).

**Q**: What does `React.memo(Component)` do?
**A**: Shallow-compares props; skips re-render if all props are referentially equal.

**Q**: Difference between `useMemo` and `useCallback`?
**A**: `useMemo(fn, deps)` caches the *result* of calling fn. `useCallback(fn, deps)` caches the *fn itself* (reference). `useCallback(fn, deps)` === `useMemo(() => fn, deps)`.

**Q**: Can hooks be called conditionally?
**A**: No. Always same order, always top level.

**Q**: What's the default for `useEffect(() => {...})` with no deps array?
**A**: Runs after every render. Usually a bug.

**Q**: How to prevent form submit reload?
**A**: `e.preventDefault()` in onSubmit handler.

**Q**: Two-way binding in React?
**A**: No built-in. You make it manually: `value` + `onChange`. This is the "controlled component" pattern.

---

## 9. Common "find the bug" patterns

### Stale closure in setTimeout
```jsx
// BUG: always logs 0
useEffect(() => {
  setTimeout(() => console.log(count), 1000);
}, []);
// FIX: add count to deps OR use ref OR use functional form
```

### Missing key
```jsx
items.map(x => <div>{x.name}</div>)  // warning, bugs
items.map(x => <div key={x.id}>{x.name}</div>)  // good
```

### State mutation (big one — coming from Angular, where mutation is fine)
```jsx
// BUG: mutates prev state, React doesn't detect change
const addItem = () => {
  todos.push(newItem);       // ❌ mutation
  setTodos(todos);            // same ref, no re-render
};
// FIX: always create new reference
setTodos([...todos, newItem]);  // ✅
```

### Direct state set from event.target in async
```jsx
// BUG: e.target is pooled in older React, may be null later
setTimeout(() => setVal(e.target.value), 500);
// FIX: capture value first
const v = e.target.value;
setTimeout(() => setVal(v), 500);
```

---

## 10. 30-minute focused cram plan

**Minute 0-5**: Read §1 (mapping table). Commit it.
**Minute 5-15**: Read §3 (useState, useEffect, useRef) and §5 (hook rules). These are 80% of the React test.
**Minute 15-25**: Type out T1, T2, T5 from §7 (counter, todo, useToggle) in your head or on a scratchpad. Build muscle memory.
**Minute 25-30**: Skim §8 and §9. These are the MCQ trap patterns.

If you had 2-3 days, add: React Router basics, Context patterns, TypeScript basics, and one real project with `create-react-app`. For a 55-min test *today*, the above is the minimum viable.

---

## 11. If you must attempt cold right now

Focus bar for survival:
- You will recognize JSX and basic components → easy 3-5 Qs
- JS fundamentals (closures, equality, hoisting) → easy 2-3 Qs
- CSS/HTML basics → easy 2-3 Qs
- React hooks MCQs → will need rapid pattern-match from §3
- Coding Qs: use T1 or T4 shapes; if they ask for a hook, use T5 shape

**Realistic score range cold (no prep)**: 40-55%.
**Realistic score range with 30min cram**: 55-70%.
**With 2-3 days**: 75-90%.

A Lead SE bar is typically 70%+ on tests like this. Postpone if you can't hit it cold.
