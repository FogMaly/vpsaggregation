// node_modules/preact/dist/preact.mjs
var n;
var t;
var r;
var u;
var i;
var f;
var o;
var e;
var l;
var c;
var a;
var s;
var h = Symbol.for("pv");
var p = {};
var y = [];
var v = /^m(i|n|o|s|text|space)$/;
var w = Array.isArray;
var d = y.slice;
var _ = Object.assign;
function g(n2) {
  n2 && n2.parentNode && n2.remove();
}
function m(r3, u3, i3, f4, o4) {
  var e3 = { type: r3, props: u3, key: i3, ref: f4, __k: null, __: null, __b: 0, __e: null, __c: null, constructor: h, __v: o4 || ++t, __i: -1, __u: 0 };
  return !o4 && n.vnode && n.vnode(e3), e3;
}
function $(n2) {
  return n2.children;
}
function x(n2, t3) {
  this.props = n2, this.context = t3, this.__g = 0;
}
function S(n2, t3) {
  if (null == t3) return n2.__ && S(n2.__, n2.__i + 1);
  for (var r3; t3 < n2.__k.length; t3++) if ((r3 = n2.__k[t3]) && r3.__e) return r3.__e;
  return "function" != typeof n2.type || n2.props.__P ? null : S(n2);
}
function C(t3) {
  var r3, u3 = t3.__v, i3 = u3.__e, f4 = [], o4 = [], e3 = t3.__P;
  e3 && ((r3 = _({ constructor: h }, u3)).__v = u3.__v + 1, n.vnode && n.vnode(r3), z(e3, r3, u3, t3.__n, e3.namespaceURI, 32 & u3.__u ? [i3] : null, f4, i3 || S(u3), 32 & u3.__u, o4), r3.__v = u3.__v, r3.__.__k[r3.__i] = r3, E(f4, r3, o4), u3.__ = u3.__e = null, r3.__e != i3 && j(r3));
}
function j(n2) {
  if ((n2 = n2.__) && n2.__c && !n2.props.__P) return n2.__e = null, n2.__k.some(function(t3) {
    return t3 && (n2.__e = t3.__e);
  }), j(n2);
}
function L(t3) {
  (8 & t3.__g || (t3.__g |= 8, u.push(t3), f++)) && i == n.debounceRendering || ((i = n.debounceRendering) || queueMicrotask)(H);
}
function H() {
  try {
    for (var n2, t3 = 1; u.length; ) u.length > t3 && u.sort(o), n2 = u.shift(), t3 = u.length, 8 & n2.__g && C(n2);
  } finally {
    (f = u.length) && (i || queueMicrotask)(H);
  }
}
function I(n2, t3, r3, u3, i3, f4, o4, e3, l3, c3, a4) {
  var s3, h3, v3, w3, d3, _3, g3 = u3.__k || y, k2 = t3.length;
  for (l3 = q(r3, t3, g3, l3, k2), s3 = 0; s3 < k2; s3++) null != (v3 = r3.__k[s3]) && (h3 = ~v3.__i && g3[v3.__i] || p, v3.__i = s3, _3 = z(n2, v3, h3, i3, f4, o4, e3, l3, c3, a4), w3 = v3.__e, (h3.ref != v3.ref || 8 & h3.__u) && (h3.ref && G(h3.ref, null, v3, h3), v3.ref && a4.push(v3.ref, v3.__c || w3, v3)), d3 = d3 || w3, 4 & v3.__u ? (l3 = A(v3, l3, n2, !h3.__v), h3.__e && (h3.__e = null)) : "function" == typeof v3.type && void 0 !== _3 ? l3 = _3 : w3 && (l3 = w3.nextSibling), v3.__u &= -21);
  return r3.__e = d3, l3;
}
function q(n2, t3, r3, u3, i3) {
  var f4, o4, e3, l3, c3, a4, s3, p3, y3, v3 = r3.length, d3 = v3, _3 = 0, g3 = 0, k2 = n2.__k = Array(i3);
  for (f4 = 0; f4 < i3; f4++) null != (o4 = t3[f4]) && "boolean" != typeof o4 && "function" != typeof o4 ? ("object" != typeof o4 || o4.constructor === String ? o4 = k2[f4] = m(null, o4) : w(o4) ? o4 = k2[f4] = m($, { children: o4 }) : o4.constructor === h && o4.__b ? o4 = k2[f4] = m(o4.type, o4.props, o4.key, o4.ref, o4.__v) : k2[f4] = o4, l3 = f4 + _3, o4.__ = n2, o4.__b = n2.__b + 1, e3 = null, ~(c3 = o4.__i = P(o4, r3, l3, d3)) && (d3--, (e3 = r3[c3]) && (e3.__u |= 2)), e3 && e3.__v ? (o4.__u |= 16, c3 == l3 - 1 ? _3-- : c3 == l3 + 1 ? _3++ : c3 != l3 && (c3 > l3 ? _3-- : _3++, g3 = 1)) : (~c3 || (i3 > v3 ? _3-- : i3 < v3 && _3++), "function" != typeof o4.type && (o4.__u |= 4))) : k2[f4] = null;
  if (g3) {
    for (a4 = [], s3 = [], f4 = 0; f4 < i3; f4++) if ((o4 = k2[f4]) && 16 & o4.__u) {
      for (_3 = 0, p3 = a4.length; _3 < p3; ) a4[y3 = _3 + p3 >> 1] < o4.__i ? _3 = y3 + 1 : p3 = y3;
      a4[_3] = o4.__i, s3[f4] = _3 + 1;
    }
    for (_3 = a4.length; f4--; ) s3[f4] && (s3[f4] == _3 ? _3-- : k2[f4].__u |= 4);
  }
  if (d3) for (f4 = 0; f4 < v3; f4++) !(e3 = r3[f4]) || 2 & e3.__u || (e3.__e == u3 && (u3 = S(e3)), J(e3, e3));
  return u3;
}
function A(n2, t3, r3, u3) {
  var i3, f4, o4, e3;
  if ("function" == typeof n2.type) {
    if (n2.props.__P) return t3;
    if (i3 = n2.__k) for (f4 = 0; f4 < i3.length; f4++) i3[f4] && (i3[f4].__ = n2, t3 = A(i3[f4], t3, r3, false));
    return t3;
  }
  for (t3 && !t3.parentNode && (t3 = S(n2)) && !t3.parentNode && (t3 = null), o4 = n2.__e, e3 = t3; e3 && 8 == e3.nodeType; ) e3 = e3.nextSibling;
  for (o4 != e3 && (!u3 && r3.moveBefore && o4.parentNode ? r3.moveBefore(o4, t3) : r3.insertBefore(o4, t3 || null)), t3 = o4; (t3 = t3 && t3.nextSibling) && 8 == t3.nodeType && !t3.data.startsWith("$s"); ) ;
  return t3;
}
function P(n2, t3, r3, u3) {
  var i3, f4 = n2.key, o4 = n2.type, e3 = t3[r3], l3 = e3 && !(2 & e3.__u);
  if (null === e3 && null == f4 || l3 && f4 == e3.key && o4 == e3.type) return r3;
  if (u3 > (l3 ? 1 : 0)) {
    for (i3 = r3 - 1; i3 >= 0; i3--) if ((e3 = t3[i3]) && !(2 & e3.__u) && f4 == e3.key && o4 == e3.type) return i3;
    for (i3 = r3 + 1; i3 < t3.length; i3++) if ((e3 = t3[i3]) && !(2 & e3.__u) && f4 == e3.key && o4 == e3.type) return i3;
  }
  return -1;
}
function T(n2, t3, r3) {
  null == r3 && (r3 = ""), "-" == t3[0] ? n2.setProperty(t3, r3) : n2[t3] = r3;
}
function N(n2, t3, r3, u3, i3) {
  var f4, o4;
  if ("style" == t3) if ("string" == typeof r3) n2.style.cssText = r3;
  else {
    if ("string" == typeof u3 && (n2.style.cssText = u3 = ""), u3) for (t3 in u3) r3 && t3 in r3 || T(n2.style, t3);
    if (r3) for (t3 in r3) u3 && r3[t3] == u3[t3] || T(n2.style, t3, r3[t3]);
  }
  else if ("o" == t3[0] && "n" == t3[1]) "function" != typeof r3 && (r3 = null), "function" != typeof u3 && (u3 = null), (n2.__e || (n2.__e = {}))[t3] = r3, r3 && u3 || (o4 = a[t3] || (a[t3] = V(t3)), (n2.__a || (n2.__a = {}))[t3] = c, f4 = t3 != (t3 = t3.replace(l, "$1")), (t3 = t3.slice(2))[0] < "a" && (t3 = t3.toLowerCase()), r3 ? n2.addEventListener(t3, o4, f4) : n2.removeEventListener(t3, o4, f4));
  else {
    if ("http://www.w3.org/2000/svg" == i3) t3 = t3.replace(/xlink(H|:h)/, "h").replace(/sName$/, "s");
    else if ("width" != t3 && "height" != t3 && "href" != t3 && "list" != t3 && "form" != t3 && "tabIndex" != t3 && "download" != t3 && "rowSpan" != t3 && "colSpan" != t3 && "role" != t3 && "popover" != t3 && t3 in n2) try {
      return void (n2[t3] = null == r3 ? "" : r3);
    } catch (n3) {
    }
    if ("function" == typeof r3) return;
    null == r3 || false === r3 && "-" != t3[4] ? n2.removeAttribute(t3) : n2.setAttribute(t3, "popover" == t3 && 1 == r3 ? "" : r3);
  }
}
function V(t3) {
  return function(r3) {
    var u3 = this.__e;
    if (u3) {
      if (u3 = u3[t3], null == r3[e]) r3[e] = c++;
      else if (r3[e] < this.__a[t3]) return;
      return u3(n.event ? n.event(r3) : r3);
    }
  };
}
function z(t3, r3, u3, i3, f4, o4, e3, l3, c3, a4) {
  var s3, p3, v3, d3, k2, b2, m3, M, C3, j2, L2, H2, q2, A3, O, P2, T3, N2, V2 = r3.type;
  if (r3.constructor !== h) return null;
  128 & u3.__u && (c3 = 32 & u3.__u, s3 = u3.__c.__z) && (r3.__u |= c3, p3 = o4 = [], 8 == s3.nodeType ? l3 = B(s3, o4) : o4.push(s3), l3 = o4[0] || l3), (s3 = n.__b) && s3(r3);
  n: if ("function" == typeof V2) {
    v3 = e3.length;
    try {
      if (M = r3.props, C3 = (s3 = V2.prototype) && s3.render, j2 = (s3 = V2.contextType) && i3[s3.__c], L2 = s3 ? j2 ? j2.props.value : s3.__ : i3, (d3 = u3.__c) ? (r3.__c = d3, 2 & d3.__g && (d3.__g |= 1)) : (C3 ? r3.__c = d3 = new V2(M, L2) : (r3.__c = d3 = new x(M, L2), d3.constructor = V2, d3.render = K), j2 && j2.sub(d3), d3.state || (d3.state = {}), d3.__n = i3, d3.__g |= 8, d3.__h = [], d3.__k = []), C3 && (d3.__s || (d3.__s = d3.state), V2.getDerivedStateFromProps && (d3.__s == d3.state && (d3.__s = _({}, d3.__s)), _(d3.__s, V2.getDerivedStateFromProps(M, d3.__s)))), k2 = d3.props, b2 = d3.state, d3.__v = r3, u3.__c) {
        if (M !== k2 && C3 && !V2.getDerivedStateFromProps && d3.componentWillReceiveProps && d3.componentWillReceiveProps(M, L2), r3.__v == u3.__v && !(8 & d3.__g) || !(4 & d3.__g) && d3.shouldComponentUpdate && false === d3.shouldComponentUpdate(M, d3.__s, L2)) {
          r3.__v != u3.__v && (d3.props = M, d3.state = d3.__s, d3.__g &= -9), r3.__e = u3.__e, r3.__k = u3.__k, r3.__k.some(function(n2) {
            n2 && (n2.__ = r3);
          }), y.push.apply(d3.__h, d3.__k), d3.__k = [], d3.__h.length && e3.push(d3), l3 = S(u3);
          break n;
        }
        d3.componentWillUpdate && d3.componentWillUpdate(M, d3.__s, L2), C3 && d3.componentDidUpdate && d3.__h.push(function() {
          d3.componentDidUpdate(k2, b2, m3);
        });
      } else C3 && !V2.getDerivedStateFromProps && d3.componentWillMount && d3.componentWillMount(), C3 && d3.componentDidMount && d3.__h.push(d3.componentDidMount);
      d3.context = L2, d3.props = M, d3.__P = t3, d3.__g &= -5, H2 = n.__r, q2 = C3 ? 25 : 0;
      do {
        d3.__g &= -9, H2 && H2(r3), s3 = d3.render(d3.props, d3.state = d3.__s, d3.context);
      } while (8 & d3.__g && ++q2 < 25);
      C3 && (y.push.apply(d3.__h, d3.__k), d3.__k = []), d3.state = d3.__s, d3.getChildContext && (i3 = _({}, i3, d3.getChildContext())), C3 && u3.__c && d3.getSnapshotBeforeUpdate && (m3 = d3.getSnapshotBeforeUpdate(k2, b2)), A3 = s3 && s3.type === $ && null == s3.key ? s3.props.children : s3, M.__P && (s3 = l3, f4 = (t3 = M.__P).namespaceURI, c3 = o4 = null, u3.props && u3.props.__P != t3 && (u3.__k.some(function(n2) {
        n2 && J(n2, n2);
      }), u3.__k = null), l3 = u3.__k ? S(u3, 0) : null), l3 = I(t3, w(A3) ? A3 : [A3], r3, u3, i3, f4, o4, e3, l3, c3, a4), M.__P && (r3.__e = null, l3 = s3), r3.__u &= -161, p3 && p3.some(g), d3.__h.length && e3.push(d3), 1 & d3.__g && (d3.__g &= -4);
    } catch (t4) {
      if (e3.length = v3, r3.__v = null, c3 || o4) if (t4 && t4.then) {
        if (r3.__u |= 128 | c3, o4) {
          for (~(T3 = o4.indexOf(l3 || void 0)) || (T3 = o4.length); (N2 = o4[T3 - 1]) && 8 == N2.nodeType; ) T3--;
          for (; T3 < o4.length; T3++) if (N2 = o4[T3]) if (o4[T3] = null, O) {
            if (N2 == P2) break;
          } else {
            if (8 != N2.nodeType) break;
            N2.data.startsWith("$s") && (P2 = B(O = N2));
          }
        }
        if (!O) {
          for (; l3 && 8 == l3.nodeType && l3.nextSibling; ) l3 = l3.nextSibling;
          O = l3;
        }
        (s3 = B(O = r3.__c.__z || (r3.__c.__z = O))) ? (r3.__e = O, l3 = s3) : r3.__e = l3, l3 = l3 && l3.nextSibling;
      } else o4 && o4.some(g);
      else r3.__e = u3.__e;
      r3.__k || (r3.__k = u3.__k || []), t4 && t4.then || D(r3), n.__e(t4, r3, u3);
    }
  } else l3 = r3.__e = F(u3.__e, r3, u3, i3, f4, o4, e3, c3, a4, t3);
  return (s3 = n.diffed) && s3(r3), l3;
}
function B(n2, t3) {
  if (n2 && 8 == n2.nodeType && n2.data.startsWith("$s")) for (var r3 = 1; n2 = n2.nextSibling; ) {
    if (8 == n2.nodeType) {
      if (n2.data.startsWith("$s")) r3++;
      else if (n2.data.startsWith("/$s") && !--r3) return n2;
    }
    t3 && t3.push(n2);
  }
}
function D(n2) {
  n2 && (n2.__c && (n2.__c.__g |= 4), n2.__k && n2.__k.some(D));
}
function E(t3, r3, u3) {
  for (var i3 = 0; i3 < u3.length; ) G(u3[i3++], u3[i3++], u3[i3++]);
  n.__c && n.__c(r3, t3), t3.some(function(r4) {
    try {
      t3 = r4.__h, r4.__h = [], t3.some(function(n2) {
        n2.call(r4);
      });
    } catch (t4) {
      n.__e(t4, r4.__v);
    }
  });
}
function F(t3, r3, u3, i3, f4, o4, e3, l3, c3, a4) {
  var s3, h3, y3, _3, k2, b2, m3, M, $2 = u3.props || p, x2 = r3.props, C3 = r3.type;
  if ("svg" == C3 ? f4 = "http://www.w3.org/2000/svg" : "math" == C3 ? f4 = "http://www.w3.org/1998/Math/MathML" : f4 || (f4 = "http://www.w3.org/1999/xhtml"), o4) {
    for (s3 = 0; s3 < o4.length; s3++) if ((k2 = o4[s3]) && (C3 ? k2.localName == C3 : 3 == k2.nodeType)) {
      t3 = k2, o4[s3] = null;
      break;
    }
  }
  if (!t3) {
    if (M = a4.ownerDocument || document, !C3) return M.createTextNode(x2);
    t3 = M.createElementNS(f4, C3, x2.is ? x2 : a4), l3 && (n.__m && n.__m(r3, o4), l3 = false), o4 = null;
  }
  if (C3) {
    if (a4 = "template" == C3 && t3.content || t3, o4 = "textarea" == C3 && null != x2.defaultValue ? null : o4 && d.call(a4.childNodes), !l3 && o4) for ($2 = {}, s3 = 0; s3 < t3.attributes.length; s3++) $2[(k2 = t3.attributes[s3]).name] = k2.value;
    for (s3 in $2) k2 = $2[s3], "dangerouslySetInnerHTML" == s3 ? y3 = k2 : "children" == s3 || s3 in x2 || "value" == s3 && "defaultValue" in x2 || "checked" == s3 && "defaultChecked" in x2 || N(t3, s3, null, k2, f4);
    for (s3 in x2) k2 = x2[s3], "children" == s3 ? _3 = k2 : "dangerouslySetInnerHTML" == s3 ? h3 = k2 : "value" == s3 ? b2 = k2 : "checked" == s3 ? m3 = k2 : l3 && "function" != typeof k2 || $2[s3] === k2 || N(t3, s3, k2, $2[s3], f4);
    h3 ? (l3 || y3 && (h3.__html == y3.__html || h3.__html == t3.innerHTML) || (t3.innerHTML = h3.__html), r3.__k = []) : (y3 && (t3.textContent = ""), ("foreignObject" == C3 || "http://www.w3.org/1998/Math/MathML" == f4 && v.test(C3)) && (f4 = "http://www.w3.org/1999/xhtml"), I(a4, w(_3) ? _3 : [_3], r3, u3, i3, f4, o4, e3, o4 ? o4[0] : u3.__k && S(u3, 0), l3, c3), o4 && o4.some(g)), l3 && "textarea" != C3 || (s3 = "value", "progress" == C3 && null == b2 ? t3.removeAttribute(s3) : null == b2 || b2 === t3[s3] && ("progress" != C3 || b2) || N(t3, s3, b2, $2[s3], f4), s3 = "checked", null != m3 && m3 != t3[s3] && N(t3, s3, m3, $2[s3], f4));
  } else $2 === x2 || l3 && t3.data == x2 || (t3.data = x2);
  return t3;
}
function G(t3, r3, u3, i3) {
  try {
    "function" == typeof t3 ? r3 ? r3.__x = t3(r3) || 1 : i3 && (i3 = i3.__c || i3.__e) && (r3 = i3.__x) && (i3.__x = null, "function" == typeof r3 ? r3() : t3(null)) : t3.current = r3;
  } catch (t4) {
    n.__e(t4, u3);
  }
}
function J(t3, r3, u3) {
  var i3, f4, o4, e3;
  if (n.unmount && n.unmount(t3), !(i3 = t3.ref) || i3.current && i3.current != t3.__e || G(i3, null, r3, t3), i3 = t3.__c) {
    if (i3.componentWillUnmount) try {
      i3.componentWillUnmount();
    } catch (t4) {
      n.__e(t4, r3);
    }
    i3.__P = i3.__n = null;
  }
  if (i3 = t3.__k) for (e3 = 0; e3 < i3.length; e3++) i3[e3] && J(i3[e3], r3, "function" != typeof t3.type || u3 && !t3.props.__P);
  !u3 && (i3 = t3.__c) && (i3 = i3.__z) && (f4 = B(i3, o4 = [])) && (i3 == t3.__e && o4.some(g), g(f4), g(i3)), u3 || g(t3.__e), t3.__e = t3.__c = t3.__ = null;
}
function K(n2, t3, r3) {
  return this.constructor(n2, r3);
}
function Q(t3, r3) {
  var u3, i3, f4, o4;
  n.__ && n.__(t3, r3), 9 == r3.nodeType && (r3 = r3.documentElement), i3 = (u3 = t3 && 32 & t3.__u) ? null : r3.__k, r3.__k = m($, { children: [t3] }), f4 = [], o4 = [], z(r3, r3.__k, i3 || p, p, r3.namespaceURI, i3 ? null : r3.firstChild ? d.call(r3.childNodes) : null, f4, i3 ? i3.__e : r3.firstChild, u3, o4), E(f4, r3.__k, o4), r3.__k.props.children = null;
}
n = { __e: function(n2, t3, r3, u3) {
  for (var i3, o4, e3; t3 = t3.__; ) if ((i3 = t3.__c) && !(1 & i3.__g)) {
    i3.__g |= 4;
    try {
      if ((e3 = (o4 = i3.constructor) && o4.getDerivedStateFromError) && i3.setState(o4.getDerivedStateFromError(n2)), i3.componentDidCatch && (i3.componentDidCatch(n2, u3 || {}), e3 = 1), e3 && 8 & i3.__g) return void (i3.__g |= 2);
    } catch (t4) {
      n2 = t4;
    }
  }
  throw f = 0, n2;
} }, t = 0, r = function(n2) {
  return null != n2 && n2.constructor === h;
}, x.prototype.setState = function(n2, t3) {
  var r3 = this.__s;
  r3 && r3 != this.state || (r3 = this.__s = _({}, this.state)), "function" == typeof n2 && (n2 = n2(_({}, r3), this.props)), n2 && (_(r3, n2), this.__v && (t3 && this.__k.push(t3), L(this)));
}, x.prototype.forceUpdate = function(n2) {
  this.__v && (this.__g |= 4, n2 && this.__h.push(n2), L(this));
}, x.prototype.render = $, u = [], f = 0, o = function(n2, t3) {
  return n2.__v.__b - t3.__v.__b;
}, e = Symbol(), l = /(PointerCapture)$|Capture$/i, c = 0, a = {}, s = 0;

// node_modules/preact/hooks/dist/hooks.mjs
var t2;
var r2;
var u2;
var i2;
var o2 = Object.is;
var f2 = 0;
var c2 = [];
var e2 = [];
var a2 = n;
var v2 = a2.__b;
var l2 = a2.__r;
var m2 = a2.diffed;
var h2 = a2.__c;
var s2 = a2.unmount;
var p2 = a2.__;
function y2(n2, t3) {
  a2.__h && a2.__h(r2, n2, f2 || t3), f2 = 0;
  var u3 = r2.__H || (r2.__H = { __: [], __h: [] });
  return n2 >= u3.__.length && u3.__.push({}), u3.__[n2];
}
function d2(n2) {
  return f2 = 1, _2(G2, n2);
}
function _2(n2, u3, i3) {
  var f4 = y2(t2++, 2);
  if (f4.t = n2, !f4.__c && (f4.__ = [i3 ? i3(u3) : G2(void 0, u3), function(n3) {
    var t3 = (f4.__N || f4.__)[0], r3 = f4.t(t3, n3);
    o2(t3, r3) || (f4.__N = [r3, f4.__[1]], f4.__c.setState({}));
  }], f4.__c = r2, !r2.__f)) {
    r2.__f = true;
    var c3 = r2.shouldComponentUpdate;
    r2.shouldComponentUpdate = function(n3, t3, r3) {
      var u4 = this.__H;
      if (!u4) return true;
      var i4 = false, f5 = this.props != n3;
      if (u4.__.some(function(n4) {
        n4.__N && (i4 = true, o2(n4.__[0], n4.__N[0]) || (f5 = true));
      }), c3) {
        var e3 = c3.call(this, n3, t3, r3);
        return i4 ? e3 || f5 : e3;
      }
      return !i4 || f5;
    };
  }
  return f4.__;
}
function A2(n2, u3) {
  var i3 = y2(t2++, 3);
  !a2.__s && E2(i3.__H, u3) && (i3.__P = true, i3.__ = n2, i3.u = u3, r2.__H.__h.push(i3));
}
function T2(n2) {
  return f2 = 5, w2(function() {
    return { current: n2 };
  }, []);
}
function w2(n2, r3) {
  var u3 = y2(t2++, 7);
  return E2(u3.__H, r3) && (u3.__ = n2(), u3.__H = r3), u3.__;
}
function b(n2, t3) {
  return f2 = 8, w2(function() {
    return n2;
  }, t3);
}
function g2() {
  var n2;
  do {
    for (; n2 = e2.shift(); ) try {
      C2(n2);
    } catch (t4) {
      a2.__e(t4, { __: (n2 = n2.__P) && n2.__v });
    }
    for (; n2 = c2.shift(); ) {
      var t3 = n2.__H;
      if (n2.__P && t3) try {
        t3.__h.some(C2), t3.__h.some(D2), t3.__h = [];
      } catch (r3) {
        t3.__h = [], a2.__e(r3, n2.__v);
      }
    }
  } while (e2.length);
}
a2.__b = function(n2) {
  r2 = null, v2 && v2(n2);
}, a2.__ = function(n2, t3) {
  n2 && t3.__k && t3.__k.__m && (n2.__m = t3.__k.__m), p2 && p2(n2, t3);
}, a2.__r = function(n2) {
  l2 && l2(n2), t2 = 0;
  var i3 = (r2 = n2.__c).__H;
  i3 && (u2 == r2 ? r2.__h = [] : (i3.__h.some(C2), i3.__h.some(D2), t2 = 0), i3.__h = [], i3.__.some(function(n3) {
    n3.__N && (n3.__ = n3.__N), n3.u = n3.__N = void 0;
  })), u2 = r2;
}, a2.diffed = function(n2) {
  m2 && m2(n2);
  var t3 = n2.__c;
  t3 && t3.__H && (t3.__H.__h.length && B2(c2.push(t3)), t3.__H.__.some(function(n3) {
    n3.u && (n3.__H = n3.u);
  })), u2 = r2 = null;
}, a2.__c = function(n2, t3) {
  t3.some(function(n3) {
    try {
      n3.__h.some(C2), n3.__h = n3.__h.filter(function(n4) {
        return !n4.__ || D2(n4);
      });
    } catch (t4) {
      n3.__h = [function() {
        throw t4;
      }];
    }
  }), h2 && h2(n2, t3);
}, a2.unmount = function(n2) {
  s2 && s2(n2);
  var t3, r3, u3 = n2.__c;
  u3 && u3.__H && (u3.__H.__.some(function(u4) {
    try {
      if (u4.__P && u4.__c) {
        if (void 0 === r3) {
          for (r3 = n2.__; r3 && (!r3.__c || !r3.__c.__P); ) r3 = r3.__;
          r3 = r3 && r3.__c;
        }
        u4.__P = r3, B2(e2.push(u4));
      } else C2(u4);
    } catch (n3) {
      t3 = n3;
    }
  }), u3.__H = void 0, t3 && a2.__e(t3, u3.__v));
};
var k = "function" == typeof requestAnimationFrame;
function z2(n2) {
  var t3, r3 = function() {
    clearTimeout(u3), k && cancelAnimationFrame(t3), setTimeout(n2);
  }, u3 = setTimeout(r3, 35);
  k && (t3 = requestAnimationFrame(r3));
}
function B2(n2) {
  1 != n2 && i2 == a2.requestAnimationFrame || ((i2 = a2.requestAnimationFrame) || z2)(g2);
}
function C2(n2) {
  var t3 = r2, u3 = n2.__c;
  "function" == typeof u3 && (n2.__c = void 0, u3()), r2 = t3;
}
function D2(n2) {
  var t3 = r2;
  n2.__c = n2.__(), r2 = t3;
}
function E2(n2, t3) {
  return !n2 || n2.length != t3.length || t3.some(function(t4, r3) {
    return !o2(t4, n2[r3]);
  });
}
function G2(n2, t3) {
  return "function" == typeof t3 ? t3(n2) : t3;
}

// node_modules/preact/jsx-runtime/dist/jsxRuntime.mjs
var f3 = Symbol.for("pv");
var o3 = 0;
function a3(t3, e3, n2, u3, a4, i3) {
  e3 || (e3 = {});
  var c3, l3, p3 = e3;
  if ("ref" in p3 && "function" != typeof t3) for (l3 in p3 = {}, e3) "ref" == l3 ? c3 = e3[l3] : p3[l3] = e3[l3];
  var s3 = { type: t3, props: p3, key: n2, ref: c3, __k: null, __: null, __b: 0, __e: null, __c: null, constructor: f3, __v: --o3, __i: -1, __u: 0 };
  return (a4 || i3) && (s3.__source = a4, s3.__self = i3), n.vnode && n.vnode(s3), s3;
}

// src/desktop/renderer/DriveIcons.tsx
function inferDriveVisualKind(fileName, isFolder = false) {
  if (isFolder) return "folder";
  const lower = fileName.toLowerCase();
  if (/\.(zip|rar|7z|tar|gz|tgz|xz|bz2|iso|dmg|bin)$/.test(lower)) return "archive";
  if (/\.(mp4|mkv|mov|avi|webm|flv|m4v|ts|wmv)$/.test(lower)) return "video";
  if (/\.(png|jpe?g|gif|webp|bmp|svg|heic|raw|cr2|nef|dng)$/.test(lower)) return "image";
  if (/\.pdf$/.test(lower)) return "pdf";
  if (/\.(doc|docx|xls|xlsx|ppt|pptx|md|txt|rtf|csv|pages|numbers|key)$/.test(lower)) return "document";
  if (/\.(mp3|wav|flac|aac|ogg|m4a)$/.test(lower)) return "audio";
  if (/\.(ts|tsx|js|jsx|py|go|rs|json|yaml|yml|sh|sql|html|css|c|cpp|h|java)$/.test(lower)) return "code";
  return "other";
}
function describeFileType(fileName, isFolder = false) {
  if (isFolder) return "\u6587\u4EF6\u5939";
  const match = fileName.match(/\.([A-Za-z0-9]{1,8})$/);
  if (match) {
    return `${match[1].toLowerCase()}\u6587\u4EF6`;
  }
  return "\u6587\u4EF6";
}
function DriveItemIcon({
  kind,
  size = 34
}) {
  if (kind === "folder") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("defs", { children: [
        /* @__PURE__ */ a3("linearGradient", { id: "dvFolderBack", x1: "0", y1: "0", x2: "0", y2: "1", children: [
          /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#ffd563" }),
          /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#f2b22b" })
        ] }),
        /* @__PURE__ */ a3("linearGradient", { id: "dvFolderFront", x1: "0", y1: "0", x2: "0", y2: "1", children: [
          /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#ffde73" }),
          /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#f6be37" })
        ] })
      ] }),
      /* @__PURE__ */ a3(
        "path",
        {
          d: "M4 10.5A3.5 3.5 0 0 1 7.5 7h8.2c1.1 0 2.1.5 2.8 1.4L20.4 11H32.5A3.5 3.5 0 0 1 36 14.5V30a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4V10.5z",
          fill: "url(#dvFolderBack)"
        }
      ),
      /* @__PURE__ */ a3("rect", { x: "4", y: "13.5", width: "32", height: "20.5", rx: "4", fill: "url(#dvFolderFront)" }),
      /* @__PURE__ */ a3("path", { d: "M4 17.5a4 4 0 0 1 4-4h24a4 4 0 0 1 4 4v1H4v-1z", fill: "rgba(255,255,255,0.28)" })
    ] });
  }
  if (kind === "archive") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("rect", { x: "6", y: "4", width: "28", height: "32", rx: "6", fill: "#2c7be5" }),
      /* @__PURE__ */ a3("rect", { x: "6", y: "4", width: "28", height: "10.5", rx: "6", fill: "#ff5a4f" }),
      /* @__PURE__ */ a3("rect", { x: "6", y: "11", width: "28", height: "7", fill: "#ff5a4f" }),
      /* @__PURE__ */ a3("rect", { x: "6", y: "17", width: "28", height: "8", fill: "#1890ff" }),
      /* @__PURE__ */ a3("rect", { x: "6", y: "25", width: "28", height: "11", rx: "6", fill: "#46c959" }),
      /* @__PURE__ */ a3("rect", { x: "6", y: "24", width: "28", height: "5", fill: "#46c959" }),
      /* @__PURE__ */ a3("rect", { x: "16.5", y: "4", width: "7", height: "32", fill: "rgba(255,255,255,0.22)" }),
      /* @__PURE__ */ a3("rect", { x: "17", y: "14", width: "6", height: "9", rx: "1.8", fill: "#ffffff" }),
      /* @__PURE__ */ a3("rect", { x: "18.6", y: "16", width: "2.8", height: "2.4", rx: "0.8", fill: "#ff5a4f" })
    ] });
  }
  if (kind === "video") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dvVidBg", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#2b3556" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#141a2e" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { x: "4", y: "5", width: "32", height: "30", rx: "6.5", fill: "url(#dvVidBg)" }),
      /* @__PURE__ */ a3("path", { d: "M4 25.5c7-3 15-4.5 32-2.5V29a6 6 0 0 1-6 6H10a6 6 0 0 1-6-6v-3.5z", fill: "rgba(59,130,246,0.24)" }),
      /* @__PURE__ */ a3("circle", { cx: "20", cy: "20", r: "8.5", fill: "rgba(255,255,255,0.18)", stroke: "rgba(255,255,255,0.85)", "stroke-width": "1.4" }),
      /* @__PURE__ */ a3("path", { d: "M18 16.4l6 3.6-6 3.6v-7.2z", fill: "#ffffff" })
    ] });
  }
  if (kind === "image") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dvImgBg", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#34d399" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#0ea5e9" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { x: "5", y: "5", width: "30", height: "30", rx: "6.5", fill: "url(#dvImgBg)" }),
      /* @__PURE__ */ a3("circle", { cx: "14.5", cy: "14", r: "3", fill: "#fef08a" }),
      /* @__PURE__ */ a3("path", { d: "M8 30l7.5-8.5 5 5.5 4.5-4.8L32 30H8z", fill: "rgba(255,255,255,0.9)" })
    ] });
  }
  if (kind === "pdf") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("path", { d: "M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z", fill: "#ef4444" }),
      /* @__PURE__ */ a3("path", { d: "M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z", fill: "#fca5a5" }),
      /* @__PURE__ */ a3("text", { x: "19", y: "28", "text-anchor": "middle", fill: "#ffffff", "font-size": "9.5", "font-weight": "800", "font-family": "sans-serif", children: "PDF" })
    ] });
  }
  if (kind === "document") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("path", { d: "M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z", fill: "#2589ff" }),
      /* @__PURE__ */ a3("path", { d: "M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z", fill: "#93c5fd" }),
      /* @__PURE__ */ a3("rect", { x: "11", y: "18", width: "16", height: "2.4", rx: "1.2", fill: "#ffffff" }),
      /* @__PURE__ */ a3("rect", { x: "11", y: "23", width: "16", height: "2.4", rx: "1.2", fill: "rgba(255,255,255,0.85)" }),
      /* @__PURE__ */ a3("rect", { x: "11", y: "28", width: "10", height: "2.4", rx: "1.2", fill: "rgba(255,255,255,0.7)" })
    ] });
  }
  if (kind === "audio") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("rect", { x: "5", y: "5", width: "30", height: "30", rx: "6.5", fill: "#8b5cf6" }),
      /* @__PURE__ */ a3("path", { d: "M17 25.5V14l11-2v11.5", fill: "none", stroke: "#ffffff", "stroke-width": "2.2", "stroke-linecap": "round", "stroke-linejoin": "round" }),
      /* @__PURE__ */ a3("circle", { cx: "14.5", cy: "26", r: "3", fill: "#ffffff" }),
      /* @__PURE__ */ a3("circle", { cx: "25.5", cy: "24", r: "3", fill: "#ffffff" })
    ] });
  }
  if (kind === "code") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
      /* @__PURE__ */ a3("rect", { x: "5", y: "5", width: "30", height: "30", rx: "6.5", fill: "#0f766e" }),
      /* @__PURE__ */ a3("path", { d: "M15.5 15.5L11 20l4.5 4.5M24.5 15.5L29 20l-4.5 4.5M21.5 13.5l-3 13", fill: "none", stroke: "#ffffff", "stroke-width": "2.2", "stroke-linecap": "round", "stroke-linejoin": "round" })
    ] });
  }
  return /* @__PURE__ */ a3("svg", { viewBox: "0 0 40 40", width: size, height: size, "aria-hidden": "true", class: "dv-svg-icon", children: [
    /* @__PURE__ */ a3("path", { d: "M9 5h14.5L32 13.5V33a3 3 0 0 1-3 3H9a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3z", fill: "#64748b" }),
    /* @__PURE__ */ a3("path", { d: "M23.5 5L32 13.5h-6a2.5 2.5 0 0 1-2.5-2.5V5z", fill: "#cbd5e1" }),
    /* @__PURE__ */ a3("rect", { x: "12", y: "20", width: "14", height: "2.4", rx: "1.2", fill: "rgba(255,255,255,0.85)" }),
    /* @__PURE__ */ a3("rect", { x: "12", y: "25.5", width: "9", height: "2.4", rx: "1.2", fill: "rgba(255,255,255,0.65)" })
  ] });
}
function DriveToolTileIcon({
  kind
}) {
  if (kind === "backup") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 44 44", width: "44", height: "44", "aria-hidden": "true", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dtBackup", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#38bdf8" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#1677ff" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { width: "44", height: "44", rx: "12", fill: "url(#dtBackup)" }),
      /* @__PURE__ */ a3("path", { d: "M11 16.5A2.5 2.5 0 0 1 13.5 14h5l2 2.2H30.5A2.5 2.5 0 0 1 33 18.7v10.8a2.5 2.5 0 0 1-2.5 2.5h-17a2.5 2.5 0 0 1-2.5-2.5V16.5z", fill: "#ffffff" }),
      /* @__PURE__ */ a3("path", { d: "M22 27.5v-6m0 0l-2.6 2.6M22 21.5l2.6 2.6", stroke: "#1677ff", "stroke-width": "2.1", "stroke-linecap": "round", "stroke-linejoin": "round", fill: "none" })
    ] });
  }
  if (kind === "mesh") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 44 44", width: "44", height: "44", "aria-hidden": "true", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dtMesh", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#60a5fa" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#4f46e5" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { width: "44", height: "44", rx: "12", fill: "url(#dtMesh)" }),
      /* @__PURE__ */ a3("rect", { x: "10", y: "14", width: "13", height: "10", rx: "2", fill: "#ffffff" }),
      /* @__PURE__ */ a3("path", { d: "M13 27h7", stroke: "#ffffff", "stroke-width": "2", "stroke-linecap": "round" }),
      /* @__PURE__ */ a3("rect", { x: "25", y: "18", width: "9", height: "12", rx: "2", fill: "rgba(255,255,255,0.9)" }),
      /* @__PURE__ */ a3("path", { d: "M24 14l4 0m0 0l-1.8-1.8M28 14l-1.8 1.8", stroke: "#dbeafe", "stroke-width": "1.8", "stroke-linecap": "round", "stroke-linejoin": "round", fill: "none" })
    ] });
  }
  if (kind === "boost") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 44 44", width: "44", height: "44", "aria-hidden": "true", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dtBoost", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#34d399" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#059669" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { width: "44", height: "44", rx: "12", fill: "url(#dtBoost)" }),
      /* @__PURE__ */ a3("path", { d: "M23.5 11L14 23.5h7.2L19.8 33 30 20.5h-7.2L23.5 11z", fill: "#ffffff" })
    ] });
  }
  if (kind === "nas") {
    return /* @__PURE__ */ a3("svg", { viewBox: "0 0 44 44", width: "44", height: "44", "aria-hidden": "true", children: [
      /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dtNas", x1: "0", y1: "0", x2: "1", y2: "1", children: [
        /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#38bdf8" }),
        /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#0284c7" })
      ] }) }),
      /* @__PURE__ */ a3("rect", { width: "44", height: "44", rx: "12", fill: "url(#dtNas)" }),
      /* @__PURE__ */ a3("rect", { x: "11", y: "12", width: "22", height: "8", rx: "2.5", fill: "#ffffff" }),
      /* @__PURE__ */ a3("rect", { x: "11", y: "23", width: "22", height: "8", rx: "2.5", fill: "rgba(255,255,255,0.88)" }),
      /* @__PURE__ */ a3("circle", { cx: "15.5", cy: "16", r: "1.5", fill: "#10b981" }),
      /* @__PURE__ */ a3("circle", { cx: "15.5", cy: "27", r: "1.5", fill: "#10b981" }),
      /* @__PURE__ */ a3("rect", { x: "20", y: "15", width: "9", height: "2", rx: "1", fill: "#0284c7", opacity: "0.45" }),
      /* @__PURE__ */ a3("rect", { x: "20", y: "26", width: "9", height: "2", rx: "1", fill: "#0284c7", opacity: "0.45" })
    ] });
  }
  return /* @__PURE__ */ a3("svg", { viewBox: "0 0 44 44", width: "44", height: "44", "aria-hidden": "true", children: [
    /* @__PURE__ */ a3("defs", { children: /* @__PURE__ */ a3("linearGradient", { id: "dtPc", x1: "0", y1: "0", x2: "1", y2: "1", children: [
      /* @__PURE__ */ a3("stop", { offset: "0%", "stop-color": "#818cf8" }),
      /* @__PURE__ */ a3("stop", { offset: "100%", "stop-color": "#6366f1" })
    ] }) }),
    /* @__PURE__ */ a3("rect", { width: "44", height: "44", rx: "12", fill: "url(#dtPc)" }),
    /* @__PURE__ */ a3("rect", { x: "10", y: "12", width: "24", height: "16", rx: "2.5", fill: "#ffffff" }),
    /* @__PURE__ */ a3("path", { d: "M16 32h12M22 28v4", stroke: "#ffffff", "stroke-width": "2.2", "stroke-linecap": "round" })
  ] });
}

// src/desktop/renderer/LedStrip.tsx
var MONO_LANE_TOKENS = [
  "var(--mono-node-0)",
  "var(--mono-node-1)",
  "var(--mono-node-2)",
  "var(--mono-node-3)",
  "var(--mono-node-4)",
  "var(--mono-node-5)",
  "var(--mono-node-6)",
  "var(--mono-node-7)"
];
function buildLaneShadeMap(providers, chunks) {
  const map = /* @__PURE__ */ new Map();
  let idx = 0;
  const assign = (id) => {
    if (!id || map.has(id)) return;
    map.set(id, MONO_LANE_TOKENS[idx % MONO_LANE_TOKENS.length]);
    idx += 1;
  };
  for (const p3 of providers) assign(p3.providerId);
  for (const c3 of chunks) {
    assign(c3.completedProviderId);
    assign(c3.activeProviderId);
    assign(c3.plannedProviderId);
  }
  return map;
}
function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
  const units = ["B", "KiB", "MiB", "GiB", "TiB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} ${units[idx]}`;
}
function formatEta(seconds) {
  if (seconds === null || !Number.isFinite(seconds) || seconds < 0) return "\u8BA1\u7B97\u4E2D\u2026";
  if (seconds < 60) return `${seconds}s`;
  const m3 = Math.floor(seconds / 60);
  const s3 = seconds % 60;
  if (m3 < 60) return `${m3}m ${s3}s`;
  const h3 = Math.floor(m3 / 60);
  return `${h3}h ${m3 % 60}m`;
}
function LedStrip(props) {
  const { chunks, providers } = props;
  const [showStreams, setShowStreams] = d2(false);
  const shadeMap = w2(() => buildLaneShadeMap(providers, chunks), [providers, chunks]);
  const computedTotal = w2(
    () => props.totalBytes || chunks.reduce((acc, c3) => acc + c3.length, 0),
    [props.totalBytes, chunks]
  );
  const computedDone = w2(
    () => props.downloadedBytes ?? chunks.reduce((acc, c3) => acc + c3.bytesCompleted, 0),
    [props.downloadedBytes, chunks]
  );
  const overallPct = props.progressPct !== void 0 ? Math.min(100, Math.max(0, props.progressPct)) : computedTotal > 0 ? Math.min(100, Number((computedDone / computedTotal * 100).toFixed(1))) : 0;
  const activeChunks = w2(
    () => chunks.filter(
      (c3) => c3.status === "downloading" || c3.status === "hedging" || c3.status === "failed"
    ),
    [chunks]
  );
  const completedCount = w2(
    () => chunks.filter((c3) => c3.status === "completed").length,
    [chunks]
  );
  return /* @__PURE__ */ a3("div", { class: "idm-wrap", children: [
    /* @__PURE__ */ a3("div", { class: "idm-overall-row", children: [
      /* @__PURE__ */ a3(
        "div",
        {
          class: "idm-overall-track",
          role: "progressbar",
          "aria-valuenow": overallPct,
          "aria-valuemin": 0,
          "aria-valuemax": 100,
          children: [
            /* @__PURE__ */ a3("div", { class: "idm-overall-fill", style: { width: `${overallPct}%` } }),
            /* @__PURE__ */ a3("div", { class: "idm-overall-gloss" })
          ]
        }
      ),
      /* @__PURE__ */ a3("span", { class: "idm-overall-pct", children: [
        overallPct.toFixed(1),
        "%"
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "idm-seg-section", children: [
      /* @__PURE__ */ a3("div", { class: "idm-seg-header", children: [
        /* @__PURE__ */ a3("span", { class: "idm-seg-label", children: [
          "\u591A\u7EBF\u7A0B\u5206\u6BB5\u52A0\u901F\uFF08\u5DF2\u5B8C\u6210 ",
          completedCount,
          "/",
          chunks.length,
          " \u6BB5 \xB7 ",
          activeChunks.length,
          " \u6761\u7EBF\u7A0B\u5E76\u53D1\u4E2D\uFF09"
        ] }),
        activeChunks.length > 0 && /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "idm-toggle-btn",
            onClick: () => setShowStreams((v3) => !v3),
            children: showStreams ? "\u6536\u8D77\u7EBF\u7A0B\u660E\u7EC6 \u25B2" : `\u67E5\u770B\u7EBF\u7A0B\u660E\u7EC6 (${activeChunks.length}) \u25BC`
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "idm-seg-frame", role: "img", "aria-label": "IDM \u591A\u6BB5\u5E76\u53D1\u8FDB\u5EA6\u6761", children: chunks.map((chunk) => {
        const owner = chunk.completedProviderId || chunk.activeProviderId || chunk.plannedProviderId;
        const shade = shadeMap.get(owner) || "var(--mono-node-0)";
        const pct = chunk.length > 0 ? Math.min(100, Math.round(chunk.bytesCompleted / chunk.length * 100)) : 0;
        const isDone = chunk.status === "completed";
        const isActive = chunk.status === "downloading" || chunk.status === "hedging";
        const isHedge = chunk.status === "hedging";
        const isFailed = chunk.status === "failed";
        const widthWeight = computedTotal > 0 ? chunk.length / computedTotal * 100 : 100 / Math.max(1, chunks.length);
        const cls = `idm-seg ${isDone ? "is-done" : isActive ? "is-active" : isFailed ? "is-failed" : "is-pending"} ${isHedge ? "is-hedging" : ""}`;
        const startMb = (chunk.offset / 1048576).toFixed(0);
        const endMb = ((chunk.offset + chunk.length) / 1048576).toFixed(0);
        const title = `\u5206\u6BB5 #${chunk.ordinal + 1} (${startMb}-${endMb} MiB) \xB7 ${isDone ? "\u5DF2\u5B8C\u6210" : isHedge ? `\u667A\u80FD\u63D0\u901F ${pct}%` : isActive ? `\u4F20\u8F93\u4E2D ${pct}%` : "\u7B49\u5F85\u4E2D"}`;
        return /* @__PURE__ */ a3(
          "div",
          {
            class: cls,
            title,
            style: {
              width: `${widthWeight}%`,
              "--seg-color": shade,
              "--seg-pct": `${isDone ? 100 : pct}%`
            },
            children: [
              /* @__PURE__ */ a3("div", { class: "idm-seg-fill", children: isActive && /* @__PURE__ */ a3("span", { class: "idm-seg-head" }) }),
              isActive && /* @__PURE__ */ a3("span", { class: "idm-seg-caret" })
            ]
          },
          chunk.chunkId
        );
      }) })
    ] }),
    showStreams && activeChunks.length > 0 && /* @__PURE__ */ a3("div", { class: "idm-conn-panel", children: /* @__PURE__ */ a3("table", { class: "idm-conn-table", children: [
      /* @__PURE__ */ a3("thead", { children: /* @__PURE__ */ a3("tr", { children: [
        /* @__PURE__ */ a3("th", { style: { width: "92px" }, children: "\u52A0\u901F\u901A\u9053" }),
        /* @__PURE__ */ a3("th", { children: "\u6587\u4EF6\u533A\u95F4" }),
        /* @__PURE__ */ a3("th", { children: "\u5DF2\u4F20\u8F93" }),
        /* @__PURE__ */ a3("th", { style: { width: "140px" }, children: "\u5355\u8DEF\u8FDB\u5EA6" }),
        /* @__PURE__ */ a3("th", { children: "\u72B6\u6001" })
      ] }) }),
      /* @__PURE__ */ a3("tbody", { children: activeChunks.slice(0, 12).map((chunk, idx) => {
        const owner = chunk.activeProviderId || chunk.plannedProviderId;
        const shade = shadeMap.get(owner) || "var(--mono-node-0)";
        const pct = chunk.length > 0 ? Math.min(100, Math.round(chunk.bytesCompleted / chunk.length * 100)) : 0;
        const startMb = (chunk.offset / 1048576).toFixed(0);
        const endMb = ((chunk.offset + chunk.length) / 1048576).toFixed(0);
        const statusText = chunk.status === "hedging" ? "\u53CC\u8DEF\u667A\u80FD\u63D0\u901F\u4E2D\u2026" : chunk.status === "failed" ? "\u81EA\u52A8\u91CD\u8FDE\u4E2D\u2026" : "\u9AD8\u901F\u4F20\u8F93\u4E2D\u2026";
        return /* @__PURE__ */ a3("tr", { children: [
          /* @__PURE__ */ a3("td", { class: "idm-num", children: [
            "\u901A\u9053 #",
            idx + 1
          ] }),
          /* @__PURE__ */ a3("td", { class: "idm-mono", children: [
            "\u5206\u6BB5 ",
            chunk.ordinal + 1,
            " \xB7 ",
            startMb,
            "\u2013",
            endMb,
            " MiB"
          ] }),
          /* @__PURE__ */ a3("td", { class: "idm-mono", children: [
            formatBytes(chunk.bytesCompleted),
            " / ",
            formatBytes(chunk.length)
          ] }),
          /* @__PURE__ */ a3("td", { children: /* @__PURE__ */ a3("div", { class: "idm-mini-track", children: /* @__PURE__ */ a3("div", { class: "idm-mini-fill", style: { width: `${pct}%`, background: shade } }) }) }),
          /* @__PURE__ */ a3("td", { class: `idm-status ${chunk.status === "hedging" ? "is-hedge" : ""}`, children: statusText })
        ] }, chunk.chunkId);
      }) })
    ] }) })
  ] });
}

// src/desktop/renderer/DashboardView.tsx
function formatStorageGb(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${Math.round(gb)} GB`;
}
function storageUsedPct(freeGb, totalGb) {
  if (!totalGb || freeGb === void 0 || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((totalGb - freeGb) / totalGb * 100)));
}
function deviceKindLabel(kind) {
  if (kind === "nas") return "\u7FA4\u6656 / \u79C1\u6709 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}
function DashboardView({
  health,
  traffic,
  totalCarriedBytes,
  trafficBars,
  meshDevices,
  defaultTargetDevice,
  visibleDriveFiles,
  onSyncWorkspace,
  onQuickUpload,
  onNavigateTab
}) {
  const nasUsedPct = storageUsedPct(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb);
  const onlineCount = meshDevices.filter((d3) => d3.online).length;
  const storageBreakdown = w2(() => {
    const buckets = {
      video: { label: "\u89C6\u9891\u5F71\u97F3", color: "#3b82f6", count: 0, bytes: 0 },
      archive: { label: "\u538B\u7F29\u5F52\u6863", color: "#f59e0b", count: 0, bytes: 0 },
      document: { label: "\u6587\u6863\u4E0E\u4EE3\u7801", color: "#10b981", count: 0, bytes: 0 },
      image: { label: "\u56FE\u7247\u7D20\u6750", color: "#ec4899", count: 0, bytes: 0 },
      other: { label: "\u5176\u4ED6\u6587\u4EF6", color: "#8b5cf6", count: 0, bytes: 0 }
    };
    let totalBytes = 0;
    for (const file of visibleDriveFiles) {
      const visual = inferDriveVisualKind(file.fileName);
      const bucketKey = visual === "video" || visual === "audio" ? "video" : visual === "archive" ? "archive" : visual === "image" ? "image" : visual === "pdf" || visual === "document" || visual === "code" ? "document" : "other";
      buckets[bucketKey].count += 1;
      buckets[bucketKey].bytes += file.sizeBytes || 0;
      totalBytes += file.sizeBytes || 0;
    }
    const items = Object.entries(buckets).map(([id, data]) => {
      const exactPct = totalBytes > 0 ? data.bytes / totalBytes * 100 : 0;
      const pctLabel = data.bytes <= 0 ? "0%" : exactPct < 1 ? "<1%" : `${Math.round(exactPct)}%`;
      return {
        id,
        ...data,
        barPct: totalBytes > 0 ? Math.max(data.bytes > 0 ? 1.5 : 0, exactPct) : 0,
        pctLabel
      };
    }).filter((item) => item.count > 0).sort((a4, b2) => b2.bytes - a4.bytes);
    return { items, totalBytes, totalCount: visibleDriveFiles.length };
  }, [visibleDriveFiles]);
  return /* @__PURE__ */ a3("section", { class: "stage-view dt-page-stack", children: [
    /* @__PURE__ */ a3("div", { class: "dt-kpi-grid", children: [
      /* @__PURE__ */ a3("div", { class: "dt-kpi-card", children: [
        /* @__PURE__ */ a3("div", { class: "dt-kpi-head", children: [
          /* @__PURE__ */ a3("span", { class: "dt-kpi-label", children: "\u5B9E\u65F6\u805A\u5408\u901F\u7387" }),
          /* @__PURE__ */ a3("span", { class: `dt-kpi-dot ${health && health.aggregateSpeedMbps > 0 ? "is-ok" : "is-muted"}` })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-val", children: [
          health ? health.aggregateSpeedMbps.toFixed(1) : "--",
          " ",
          /* @__PURE__ */ a3("span", { class: "dt-kpi-unit", children: "Mbps" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-sub", children: "\u591A\u901A\u9053\u5E76\u53D1\u8C03\u5EA6 \xB7 \u7ED5\u4EE3\u7406\u76F4\u8FDE" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-kpi-card", children: [
        /* @__PURE__ */ a3("div", { class: "dt-kpi-head", children: [
          /* @__PURE__ */ a3("span", { class: "dt-kpi-label", children: "\u8FD1 7 \u65E5\u627F\u8F7D\u6D41\u91CF" }),
          /* @__PURE__ */ a3("span", { class: "dt-kpi-dot is-accent" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-val", children: [
          traffic ? traffic.totalGb.toFixed(2) : formatBytes(totalCarriedBytes),
          " ",
          traffic && /* @__PURE__ */ a3("span", { class: "dt-kpi-unit", children: "GiB" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-sub", children: traffic ? `\u7D2F\u8BA1 ${traffic.totalTransfers} \u6B21\u6210\u529F\u4F20\u8F93 \xB7 \u5747\u901F ${traffic.avgMbps.toFixed(1)} Mbps` : "\u7ED1\u5B9A\u8BBE\u5907\u540E\u81EA\u52A8\u6C47\u603B" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-kpi-card", children: [
        /* @__PURE__ */ a3("div", { class: "dt-kpi-head", children: [
          /* @__PURE__ */ a3("span", { class: "dt-kpi-label", children: "\u5DF2\u4E92\u8054\u8BBE\u5907" }),
          /* @__PURE__ */ a3("span", { class: `dt-kpi-dot ${onlineCount > 0 ? "is-ok" : "is-muted"}` })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-val", children: traffic ? `${traffic.onlineDevices} / ${traffic.totalDevices}` : `${onlineCount} / ${meshDevices.length}` }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-sub", children: "NAS \xB7 Windows \xB7 macOS \u9AD8\u901F\u4E92\u901A" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-kpi-card", children: [
        /* @__PURE__ */ a3("div", { class: "dt-kpi-head", children: [
          /* @__PURE__ */ a3("span", { class: "dt-kpi-label", children: "\u9ED8\u8BA4\u5B58\u50A8\u5E93" }),
          /* @__PURE__ */ a3("span", { class: "dt-kpi-pct", children: [
            nasUsedPct,
            "% \u5DF2\u7528"
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-val", style: { fontSize: "17px" }, children: defaultTargetDevice.name }),
        /* @__PURE__ */ a3("div", { class: "dt-kpi-sub", children: defaultTargetDevice.storageTotalGb ? `\u53EF\u7528 ${formatStorageGb(defaultTargetDevice.storageFreeGb)} / ${formatStorageGb(defaultTargetDevice.storageTotalGb)}` : defaultTargetDevice.lastSeenAt }),
        defaultTargetDevice.storageTotalGb && /* @__PURE__ */ a3("div", { class: "nas-mini-bar", style: { marginTop: "6px" }, children: /* @__PURE__ */ a3("div", { class: "nas-mini-fill", style: { width: `${nasUsedPct}%` } }) })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "dash-grid-2", children: [
      /* @__PURE__ */ a3("div", { class: "panel-card", children: [
        /* @__PURE__ */ a3("div", { class: "section-head", style: { marginTop: 0 }, children: [
          /* @__PURE__ */ a3("div", { children: [
            /* @__PURE__ */ a3("h2", { children: "\u8FD1 7 \u65E5\u6D41\u91CF\u627F\u8F7D\u8D8B\u52BF" }),
            /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: "\u6309\u65E5\u6C47\u603B\u591A\u901A\u9053\u5B9E\u9645\u541E\u5410\u91CF\uFF08GiB\uFF09" })
          ] }),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => void onSyncWorkspace(), children: "\u5237\u65B0\u7EDF\u8BA1" })
        ] }),
        trafficBars.length === 0 ? /* @__PURE__ */ a3("div", { class: "empty-box", children: "\u6682\u65E0\u8FD1 7 \u65E5\u6D41\u91CF\u8BB0\u5F55" }) : /* @__PURE__ */ a3("div", { class: "traffic-chart", children: trafficBars.map((bar) => /* @__PURE__ */ a3(
          "div",
          {
            class: "traffic-col",
            title: `${bar.day}\uFF1A${bar.gb} GiB${bar.transfers !== void 0 ? ` \xB7 ${bar.transfers} \u6B21\u4F20\u8F93` : ""}${bar.avgMbps ? ` \xB7 \u5747\u901F ${bar.avgMbps.toFixed(1)} Mbps` : ""}`,
            children: [
              /* @__PURE__ */ a3("div", { class: "traffic-val", children: bar.gb }),
              /* @__PURE__ */ a3("div", { class: "traffic-bar-track", children: /* @__PURE__ */ a3("div", { class: "traffic-bar-fill", style: { height: `${bar.pct}%` } }) }),
              /* @__PURE__ */ a3("div", { class: "traffic-day", children: bar.day })
            ]
          },
          bar.day
        )) })
      ] }),
      /* @__PURE__ */ a3("div", { class: "panel-card", children: [
        /* @__PURE__ */ a3("div", { class: "section-head", style: { marginTop: 0 }, children: [
          /* @__PURE__ */ a3("div", { children: [
            /* @__PURE__ */ a3("h2", { children: "\u4E91\u76D8\u6587\u4EF6\u5206\u7C7B\u5360\u7528" }),
            /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: [
              "\u5171 ",
              storageBreakdown.totalCount,
              " \u4E2A\u6D3B\u8DC3\u6587\u4EF6 \xB7 \u5408\u8BA1 ",
              formatBytes(storageBreakdown.totalBytes)
            ] })
          ] }),
          /* @__PURE__ */ a3("button", { type: "button", class: "inline-link", onClick: () => onNavigateTab("drive"), children: "\u8FDB\u5165\u4E91\u76D8 \u2192" })
        ] }),
        storageBreakdown.items.length === 0 ? /* @__PURE__ */ a3("div", { class: "empty-box", children: "\u4E91\u76D8\u6682\u65E0\u6587\u4EF6\u8BB0\u5F55" }) : /* @__PURE__ */ a3("div", { class: "dt-breakdown-wrap", children: [
          /* @__PURE__ */ a3("div", { class: "dt-seg-bar", "aria-label": "\u6587\u4EF6\u5206\u7C7B\u5360\u6BD4\u6761", children: storageBreakdown.items.map((item) => /* @__PURE__ */ a3(
            "div",
            {
              class: "dt-seg-slice",
              style: { width: `${item.barPct}%`, background: item.color },
              title: `${item.label}\uFF1A${formatBytes(item.bytes)} (${item.pctLabel})`
            },
            item.id
          )) }),
          /* @__PURE__ */ a3("div", { class: "dt-breakdown-rows", children: storageBreakdown.items.map((item) => /* @__PURE__ */ a3("div", { class: "dt-breakdown-row", children: [
            /* @__PURE__ */ a3("div", { class: "dt-breakdown-left", children: [
              /* @__PURE__ */ a3("span", { class: "dt-swatch", style: { background: item.color } }),
              /* @__PURE__ */ a3("span", { class: "dt-breakdown-name", children: item.label }),
              /* @__PURE__ */ a3("span", { class: "dv-folder-count-chip", children: [
                item.count,
                " \u9879"
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "dt-breakdown-right", children: [
              /* @__PURE__ */ a3("strong", { children: formatBytes(item.bytes) }),
              /* @__PURE__ */ a3("span", { class: "cell-sub", children: item.pctLabel })
            ] })
          ] }, item.id)) })
        ] })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "panel-card", children: [
      /* @__PURE__ */ a3("div", { class: "section-head", style: { marginTop: 0 }, children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("h2", { children: "\u8BBE\u5907\u4E92\u8054\u901A\u9053\u72B6\u6001" }),
          /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: [
            "\u6700\u8FD1\u5FC3\u8DF3\uFF1A",
            health?.lastHeartbeatAt ? health.lastHeartbeatAt.slice(11, 19) : "\u540C\u6B65\u4E2D",
            " \xB7 \u540E\u53F0\u670D\u52A1 fognasd PID",
            " ",
            health?.pid ?? "--"
          ] })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "inline-link", onClick: () => onNavigateTab("devices"), children: "\u7BA1\u7406\u5168\u90E8\u8BBE\u5907 \u2192" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dash-device-list", children: meshDevices.map((dev) => {
        const pct = storageUsedPct(dev.storageFreeGb, dev.storageTotalGb);
        return /* @__PURE__ */ a3("div", { class: "dash-device-row", children: [
          /* @__PURE__ */ a3("div", { class: "dash-dev-left", style: { flex: 1, minWidth: 0 }, children: [
            /* @__PURE__ */ a3("span", { class: `status-dot ${dev.online ? "dot-ok" : "dot-idle"}` }),
            /* @__PURE__ */ a3("div", { style: { minWidth: 0 }, children: [
              /* @__PURE__ */ a3("div", { class: "cell-primary", children: [
                dev.name,
                dev.isDefaultTarget && /* @__PURE__ */ a3("span", { class: "default-chip", children: "\u9ED8\u8BA4\u5B58\u5165" }),
                dev.isCurrentDevice && /* @__PURE__ */ a3("span", { class: "current-chip", style: { marginLeft: "6px" }, children: "\u672C\u673A" })
              ] }),
              /* @__PURE__ */ a3("div", { class: "cell-sub", children: [
                deviceKindLabel(dev.kind),
                " \xB7 ",
                dev.lastSeenAt,
                dev.storageTotalGb ? ` \xB7 \u5269\u4F59 ${formatStorageGb(dev.storageFreeGb)} / ${formatStorageGb(dev.storageTotalGb)} (${pct}% \u5DF2\u7528)` : ""
              ] })
            ] })
          ] }),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => {
                if (dev.isCurrentDevice) onNavigateTab("drive");
                else onQuickUpload(dev.nodeId, dev.name);
              },
              children: dev.isCurrentDevice ? "\u53BB\u4E91\u76D8" : "\u53D1\u6587\u4EF6"
            }
          )
        ] }, dev.nodeId);
      }) })
    ] })
  ] });
}

// src/shared/reverse-relay-config.ts
var REVERSE_RELAY_NODE_ID_RE = /^[a-z][a-z0-9-]{0,55}$/;
var REVERSE_RELAY_USER_RE = /^fog-r-[a-z0-9][a-z0-9-]{0,23}$/;
var ED25519_BLOB_PREFIX = [
  0,
  0,
  0,
  11,
  115,
  115,
  104,
  45,
  101,
  100,
  50,
  53,
  53,
  49,
  57,
  0,
  0,
  0,
  32
];
function decodeBase64Strict(input) {
  if (!/^[A-Za-z0-9+/]+={0,2}$/.test(input) || input.length % 4 !== 0) {
    throw new Error("SSH \u516C\u94A5 Base64 \u7F16\u7801\u65E0\u6548");
  }
  if (typeof Buffer !== "undefined") {
    return new Uint8Array(Buffer.from(input, "base64"));
  }
  const binary = atob(input);
  const out = new Uint8Array(binary.length);
  for (let i3 = 0; i3 < binary.length; i3 += 1) {
    out[i3] = binary.charCodeAt(i3);
  }
  return out;
}
function normalizeUnadornedEd25519PublicKey(raw) {
  const fields = String(raw || "").trim().split(/\s+/).filter(Boolean);
  if (fields.length < 2 || fields[0] !== "ssh-ed25519") {
    throw new Error("\u9700\u8981\u6807\u51C6\u7684 ssh-ed25519 \u516C\u94A5\uFF08\u683C\u5F0F\uFF1Assh-ed25519 AAAA...\uFF09");
  }
  const blob = decodeBase64Strict(fields[1]);
  if (blob.length !== 51) {
    throw new Error("Ed25519 SSH \u516C\u94A5\u957F\u5EA6\u65E0\u6548\uFF08\u671F\u671B 51 \u5B57\u8282\u516C\u94A5\u8F7D\u8377\uFF09");
  }
  for (let i3 = 0; i3 < ED25519_BLOB_PREFIX.length; i3 += 1) {
    if (blob[i3] !== ED25519_BLOB_PREFIX[i3]) {
      throw new Error("Ed25519 SSH \u516C\u94A5\u8F7D\u8377\u5934\u90E8\u65E0\u6548");
    }
  }
  return `ssh-ed25519 ${fields[1]}`;
}
function suggestReverseRelayUser(nodeId) {
  const cleaned = String(nodeId || "").trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "").replace(/^fog-r-/, "");
  const body = (cleaned || "win01").slice(0, 24).replace(/-+$/, "") || "win01";
  const candidate = `fog-r-${body}`;
  return REVERSE_RELAY_USER_RE.test(candidate) ? candidate : "fog-r-win01";
}
function suggestReverseRelayNodeId(rawNodeId) {
  const cleaned = String(rawNodeId || "").trim().toLowerCase().replace(/[^a-z0-9-]+/g, "-").replace(/^-+|-+$/g, "");
  const normalized = /^[a-z]/.test(cleaned) ? cleaned.slice(0, 56) : `win-${cleaned || "home-01"}`.slice(0, 56);
  return REVERSE_RELAY_NODE_ID_RE.test(normalized) ? normalized : "home-win-01";
}
function buildReverseRelayRosterJson(input) {
  const origin = String(input.relayOrigin || "https://nas.fogidc.com").trim().toLowerCase().replace(/\/+$/, "");
  let cleanKey = "ssh-ed25519 <\u8BF7\u5148\u70B9\u51FB\u751F\u6210\u672C\u673A\u5BC6\u94A5>";
  if (input.publicKey && input.publicKey.trim()) {
    try {
      cleanKey = normalizeUnadornedEd25519PublicKey(input.publicKey);
    } catch {
      cleanKey = input.publicKey.trim();
    }
  }
  const roster = {
    origin,
    origin_ip: input.originIp || "172.17.0.1",
    safeline_ip: input.safelineIp || "172.17.0.2",
    origin_port: input.originPort || 34181,
    nodes: [
      {
        node_id: input.nodeId || "home-win-01",
        ssh_user: input.sshUser || "fog-r-win01",
        remote_port: Number(input.remotePort) || 34201,
        public_key: cleanKey,
        allow_upload: Boolean(input.allowUpload)
      }
    ]
  };
  return JSON.stringify(roster, null, 2);
}
function buildNasSshJumpConfig(input = {}) {
  const nasUser = (input.nasUser || "<\u4F60\u7684\u7FA4\u6656\u8D26\u53F7>").trim() || "<\u4F60\u7684\u7FA4\u6656\u8D26\u53F7>";
  const jumpKey = (input.jumpKeyPath || "~/.ssh/id_ed25519_fognas_jump").trim();
  const nasKey = (input.nasKeyPath || "~/.ssh/id_ed25519").trim();
  const cnHost = (input.cnRelayHost || "140.210.12.189").trim();
  const usHost = (input.usRelayHost || "104.224.159.15").trim();
  const sshPort = Number(input.sshPort) || 22;
  return [
    "# FogNAS \u7FA4\u6656 SA6400 \u72EC\u7ACB SSH \u8DF3\u677F\u914D\u7F6E\uFF08\u4E0E deploy/data-path/nas-access \u4FDD\u6301\u4E00\u81F4\uFF09",
    "# \u4F7F\u7528\u65B9\u5F0F\uFF1Assh fognas-sa6400-cn\uFF08\u56FD\u5185 4H8G \u4E3B\u8DEF\uFF09\u6216 ssh fognas-sa6400-us\uFF08\u7F8E\u56FD 2H2G \u5907\u8DEF\uFF09",
    "",
    "Host fognas-jump-cn",
    `    HostName ${cnHost}`,
    `    Port ${sshPort}`,
    "    User fog-j-sa6400",
    `    IdentityFile ${jumpKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-sa6400-cn",
    "    ProxyJump fognas-jump-cn",
    "    HostName 127.0.0.1",
    "    Port 34183",
    "    HostKeyAlias fognas-sa6400-internal",
    `    User ${nasUser}`,
    `    IdentityFile ${nasKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-jump-us",
    `    HostName ${usHost}`,
    `    Port ${sshPort}`,
    "    User fog-j-sa6400",
    `    IdentityFile ${jumpKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes",
    "",
    "Host fognas-sa6400-us",
    "    ProxyJump fognas-jump-us",
    "    HostName 127.0.0.1",
    "    Port 34183",
    "    HostKeyAlias fognas-sa6400-internal",
    `    User ${nasUser}`,
    `    IdentityFile ${nasKey}`,
    "    IdentitiesOnly yes",
    "    StrictHostKeyChecking yes"
  ].join("\n");
}

// src/shared/provider-command.ts
function shellQuote(value) {
  const clean = value.replace(/[\r\n\0]/g, "").trim();
  if (/^[A-Za-z0-9_./:@%+=,-]+$/.test(clean)) {
    return clean;
  }
  return `'${clean.replace(/'/g, "'\\''")}'`;
}
function normalizeControlBase(controlUrl) {
  const raw = (controlUrl || "https://v.fogidc.com").trim().replace(/\/+$/, "");
  return raw.endsWith("/api") ? raw.slice(0, -4) : raw;
}
function buildProviderInstallCommand(opts) {
  const controlBase = normalizeControlBase(opts.controlUrl);
  const apiEndpoint = `${controlBase}/api`;
  const tlsPort = Math.max(1, Math.min(65535, Math.floor(Number(opts.tlsPort || 18444))));
  const dataRoot = (opts.dataRoot || "/srv/fognas-provider").trim() || "/srv/fognas-provider";
  const publicHost = (opts.publicHost || "<PUBLIC_IP_OR_DOMAIN>").trim();
  const nodeId = (opts.nodeId || "").trim();
  const nodeName = (opts.nodeName || "").trim();
  const region = (opts.region || "").trim().toUpperCase();
  const authMode = opts.authMode || "token-stdin";
  const args = ["-e", shellQuote(apiEndpoint)];
  if (authMode === "token-stdin") {
    args.push("--token-stdin");
  } else if (authMode === "enrollment-key-stdin") {
    args.push("--enrollment-key-stdin");
  }
  if (nodeId) {
    args.push("--node-id", shellQuote(nodeId));
  }
  if (nodeName) {
    args.push("--node-name", shellQuote(nodeName));
  }
  args.push("--public-host", shellQuote(publicHost));
  if (tlsPort !== 18444) {
    args.push("--tls-port", String(tlsPort));
  }
  if (region) {
    args.push("--region", shellQuote(region));
  }
  if (dataRoot !== "/srv/fognas-provider") {
    args.push("--root", shellQuote(dataRoot));
  }
  if (opts.certPath && opts.certPath.trim()) {
    args.push("--cert", shellQuote(opts.certPath));
  }
  if (opts.keyPath && opts.keyPath.trim()) {
    args.push("--key", shellQuote(opts.keyPath));
  }
  if (opts.caPath && opts.caPath.trim()) {
    args.push("--ca-file", shellQuote(opts.caPath));
  }
  if (opts.allowUpload) {
    args.push("--allow-upload");
  }
  return `curl -fsSL ${shellQuote(`${controlBase}/install-provider.sh`)} | sudo bash -s -- ${args.join(" ")}`;
}

// src/desktop/renderer/errorText.ts
function errorText(err) {
  if (err instanceof Error) return err.message;
  if (typeof err === "string") return err;
  return String(err);
}

// src/desktop/renderer/ExternalNodeWizardModal.tsx
function reverseRunStateMeta(status) {
  if (!status) return { label: "\u68C0\u6D4B\u4E2D", cls: "" };
  if (!status.supported) return { label: "\u4EC5 Windows \u5185\u7F6E", cls: "" };
  if (status.runState === "running") return { label: `\u8FD0\u884C\u4E2D (PID ${status.pid ?? "-"})`, cls: "is-ok" };
  if (status.runState === "disabled") return { label: "\u5DF2\u6682\u505C", cls: "" };
  if (status.runState === "error") return { label: "\u8FDE\u63A5\u5F02\u5E38", cls: "is-warn" };
  if (status.runState === "stopped") return { label: "\u5F85\u91CD\u8FDE", cls: "is-warn" };
  return { label: "\u5F85\u914D\u7F6E", cls: "" };
}
function ExternalNodeWizardModal({
  controlUrl,
  currentNodeId,
  initialTab = "guide",
  initialMode = "direct",
  readiness,
  loadingReadiness,
  onRefreshReadiness,
  reverseStatus,
  loadingReverseStatus,
  onRefreshReverseStatus,
  onClose,
  onToast
}) {
  const [activeTab, setActiveTab] = d2(initialTab);
  const [accessMode, setAccessMode] = d2(initialMode);
  const [nodeId, setNodeId] = d2("ext-jp-01");
  const [nodeName, setNodeName] = d2("External Node 01");
  const [publicHost, setPublicHost] = d2("");
  const [tlsPort, setTlsPort] = d2(String(readiness?.defaultTlsPort || 18444));
  const [region, setRegion] = d2("JP");
  const [dataRoot, setDataRoot] = d2("/srv/fognas-provider");
  const [authMode, setAuthMode] = d2("token-stdin");
  const [allowUpload, setAllowUpload] = d2(false);
  const defaultRevNodeId = reverseStatus?.config?.node_id || suggestReverseRelayNodeId(currentNodeId || "home-win-01");
  const defaultRevOrigin = reverseStatus?.config?.relay_origin || readiness?.reverseRelayOrigin || "https://nas.fogidc.com";
  const defaultRevHost = reverseStatus?.config?.ssh_host || defaultRevOrigin.replace(/^https?:\/\//i, "").replace(/\/.*$/, "") || "nas.fogidc.com";
  const [revNodeId, setRevNodeId] = d2(defaultRevNodeId);
  const [revOrigin, setRevOrigin] = d2(defaultRevOrigin);
  const [revSshHost, setRevSshHost] = d2(defaultRevHost);
  const [revSshUser, setRevSshUser] = d2(
    reverseStatus?.config?.ssh_user || suggestReverseRelayUser(defaultRevNodeId)
  );
  const [revUserTouched, setRevUserTouched] = d2(Boolean(reverseStatus?.config?.ssh_user));
  const [revSshPort, setRevSshPort] = d2(String(reverseStatus?.config?.ssh_port || 22));
  const [revRemotePort, setRevRemotePort] = d2(String(reverseStatus?.config?.remote_port || 34201));
  const [revKnownHosts, setRevKnownHosts] = d2("");
  const [revUseDaemonToken, setRevUseDaemonToken] = d2(!reverseStatus?.files.nodeToken);
  const [revNodeToken, setRevNodeToken] = d2("");
  const [revAllowUpload, setRevAllowUpload] = d2(false);
  const [revBusy, setRevBusy] = d2(false);
  const [revFormError, setRevFormError] = d2("");
  const [hydratedFromConfig, setHydratedFromConfig] = d2(Boolean(reverseStatus?.config));
  A2(() => {
    if (!hydratedFromConfig && reverseStatus?.config) {
      setRevNodeId(reverseStatus.config.node_id);
      setRevOrigin(reverseStatus.config.relay_origin);
      setRevSshHost(reverseStatus.config.ssh_host);
      setRevSshUser(reverseStatus.config.ssh_user);
      setRevUserTouched(true);
      setRevSshPort(String(reverseStatus.config.ssh_port));
      setRevRemotePort(String(reverseStatus.config.remote_port));
      setRevUseDaemonToken(!reverseStatus.files.nodeToken);
      setHydratedFromConfig(true);
    }
  }, [hydratedFromConfig, reverseStatus]);
  A2(() => {
    const onKey = (e3) => {
      if (e3.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const effectiveControlBase = w2(
    () => normalizeControlBase(controlUrl || "https://v.fogidc.com"),
    [controlUrl]
  );
  const installCmd = w2(
    () => buildProviderInstallCommand({
      controlUrl: effectiveControlBase,
      nodeId: nodeId.trim() || "ext-node-01",
      nodeName: nodeName.trim() || void 0,
      publicHost: publicHost.trim() || "<YOUR_PUBLIC_IP>",
      tlsPort: Number(tlsPort) || 18444,
      region: region.trim() || void 0,
      dataRoot: dataRoot.trim() || "/srv/fognas-provider",
      authMode,
      allowUpload
    }),
    [effectiveControlBase, nodeId, nodeName, publicHost, tlsPort, region, dataRoot, authMode, allowUpload]
  );
  const rosterJson = w2(
    () => buildReverseRelayRosterJson({
      relayOrigin: revOrigin.trim() || "https://nas.fogidc.com",
      nodeId: revNodeId.trim() || "home-win-01",
      sshUser: revSshUser.trim() || "fog-r-win01",
      remotePort: Number(revRemotePort) || 34201,
      publicKey: reverseStatus?.publicKey || "",
      allowUpload: revAllowUpload
    }),
    [revOrigin, revNodeId, revSshUser, revRemotePort, reverseStatus?.publicKey, revAllowUpload]
  );
  const copyText = (text, okMsg) => {
    try {
      window.fognasDesktop.writeClipboard(text);
      onToast?.("ok", okMsg);
    } catch {
      onToast?.("err", "\u590D\u5236\u5931\u8D25\uFF0C\u8BF7\u624B\u52A8\u9009\u4E2D\u590D\u5236");
    }
  };
  const handleGenerateKeypair = async (force = false) => {
    if (!window.fognasDesktop?.generateReverseProviderKeypair) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.generateReverseProviderKeypair(force);
      await onRefreshReverseStatus();
      onToast?.("ok", force ? "\u5DF2\u91CD\u65B0\u751F\u6210\u672C\u673A Ed25519 \u5BC6\u94A5\u5BF9" : "\u5DF2\u751F\u6210\u672C\u673A Ed25519 \u5BC6\u94A5\u5BF9\uFF08\u79C1\u94A5\u5DF2\u6536\u7D27\u81F3\u5F53\u524D\u7528\u6237 ACL\uFF09");
    } catch (err) {
      const msg = errorText(err) || "\u5BC6\u94A5\u751F\u6210\u5931\u8D25";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };
  const handleSaveReverseConfig = async (startImmediately) => {
    if (!window.fognasDesktop?.configureReverseProvider) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.configureReverseProvider({
        controlUrl: effectiveControlBase,
        nodeId: revNodeId.trim(),
        relayOrigin: revOrigin.trim(),
        sshHost: revSshHost.trim(),
        sshUser: revSshUser.trim(),
        sshPort: Number(revSshPort),
        remotePort: Number(revRemotePort),
        knownHosts: revKnownHosts.trim() ? revKnownHosts : void 0,
        nodeToken: revUseDaemonToken ? void 0 : revNodeToken.trim() || void 0,
        useDaemonToken: revUseDaemonToken,
        enabled: startImmediately
      });
      setRevNodeToken("");
      await onRefreshReverseStatus();
      onToast?.(
        "ok",
        startImmediately ? "\u53CD\u5411\u4E2D\u7EE7\u914D\u7F6E\u5DF2\u4FDD\u5B58\u5E76\u5C1D\u8BD5\u542F\u52A8\u96A7\u9053" : "\u53CD\u5411\u4E2D\u7EE7\u914D\u7F6E\u5DF2\u4FDD\u5B58\uFF08\u6682\u672A\u542F\u52A8\uFF0C\u5F85\u7BA1\u7406\u5458\u914D\u7F6E\u670D\u52A1\u7AEF\u540E\u5F00\u542F\uFF09"
      );
    } catch (err) {
      const msg = errorText(err) || "\u4FDD\u5B58\u914D\u7F6E\u5931\u8D25";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };
  const handleToggleReverse = async (enabled) => {
    if (!window.fognasDesktop?.setReverseProviderEnabled) return;
    setRevBusy(true);
    setRevFormError("");
    try {
      await window.fognasDesktop.setReverseProviderEnabled(enabled);
      await onRefreshReverseStatus();
      onToast?.("info", enabled ? "\u5DF2\u542F\u52A8\u672C\u673A OpenSSH \u53CD\u5411\u4E2D\u7EE7" : "\u5DF2\u6682\u505C\u672C\u673A\u53CD\u5411\u4E2D\u7EE7\uFF08\u4FDD\u7559\u914D\u7F6E\u4E0E\u5BC6\u94A5\uFF09");
    } catch (err) {
      const msg = errorText(err) || "\u64CD\u4F5C\u5931\u8D25";
      setRevFormError(msg);
      onToast?.("err", msg);
    } finally {
      setRevBusy(false);
    }
  };
  const runMeta = reverseRunStateMeta(reverseStatus);
  return /* @__PURE__ */ a3(
    "div",
    {
      class: "modal-backdrop",
      onClick: (e3) => {
        if (e3.target === e3.currentTarget) onClose();
      },
      children: /* @__PURE__ */ a3("div", { class: "home-modal ext-wiz-modal", role: "dialog", "aria-modal": "true", "aria-label": "\u5916\u90E8\u4F20\u8F93\u8282\u70B9\u63A5\u5165\u5411\u5BFC", children: [
        /* @__PURE__ */ a3("div", { class: "ext-wiz-head", children: [
          /* @__PURE__ */ a3("div", { children: [
            /* @__PURE__ */ a3("h3", { children: "\u63A5\u5165\u5916\u90E8\u4F20\u8F93\u8282\u70B9" }),
            /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: "\u652F\u6301\u516C\u7F51 VPS \u76F4\u8FDE\uFF08\u9636\u6BB5 1\uFF09\u4E0E\u65E0\u516C\u7F51 IP \u4E3B\u673A OpenSSH \u53CD\u5411\u4E2D\u7EE7\uFF08\u9636\u6BB5 2\uFF09\uFF0C\u5168\u7A0B\u96F6 Tailscale\u3002" })
          ] }),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: onClose, children: "\u5173\u95ED" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "ext-wiz-tabs", role: "tablist", children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              role: "tab",
              "aria-selected": activeTab === "guide",
              class: `ext-wiz-tab ${activeTab === "guide" ? "is-active" : ""}`,
              onClick: () => setActiveTab("guide"),
              children: "\u63A5\u5165\u914D\u7F6E\uFF08\u9636\u6BB5 1 / 2\uFF09"
            }
          ),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              role: "tab",
              "aria-selected": activeTab === "readiness",
              class: `ext-wiz-tab ${activeTab === "readiness" ? "is-active" : ""}`,
              onClick: () => {
                setActiveTab("readiness");
                void onRefreshReadiness();
              },
              children: [
                "\u8282\u70B9\u5C31\u7EEA\u8BCA\u65AD",
                readiness?.supported && /* @__PURE__ */ a3("span", { class: "ext-wiz-tab-count", children: [
                  readiness.summary.readyProviders,
                  "/",
                  readiness.summary.totalProviders
                ] })
              ]
            }
          )
        ] }),
        activeTab === "guide" && /* @__PURE__ */ a3("div", { class: "ext-wiz-body", children: [
          /* @__PURE__ */ a3("div", { class: "ext-wiz-mode-grid", children: [
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `ext-wiz-mode-card ext-wiz-mode-btn ${accessMode === "direct" ? "is-selected" : ""}`,
                onClick: () => setAccessMode("direct"),
                children: [
                  /* @__PURE__ */ a3("div", { class: "ext-wiz-mode-top", children: [
                    /* @__PURE__ */ a3("strong", { children: "\u516C\u7F51 IP / \u7AEF\u53E3\u8F6C\u53D1\u76F4\u8FDE" }),
                    /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-ok", children: "\u9636\u6BB5 1 \xB7 Linux" })
                  ] }),
                  /* @__PURE__ */ a3("p", { children: [
                    "\u9002\u7528\u4E8E\u65B0 VPS \u6216\u8DEF\u7531\u5668\u53EF\u6620\u5C04\u7AEF\u53E3\u7684\u81EA\u6709\u4E3B\u673A\u3002\u590D\u7528\u79C1\u6709 CA + ",
                    /* @__PURE__ */ a3("code", { children: "18444" }),
                    " TLS +",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "direct_https" }),
                    "\uFF0C\u975E root \u53CC\u670D\u52A1\u8FD0\u884C\u3002"
                  ] })
                ]
              }
            ),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `ext-wiz-mode-card ext-wiz-mode-btn ${accessMode === "reverse" ? "is-selected" : ""}`,
                onClick: () => {
                  setAccessMode("reverse");
                  void onRefreshReverseStatus();
                },
                children: [
                  /* @__PURE__ */ a3("div", { class: "ext-wiz-mode-top", children: [
                    /* @__PURE__ */ a3("strong", { children: "\u65E0\u516C\u7F51 IP \xB7 OpenSSH \u53CD\u5411\u4E2D\u7EE7" }),
                    /* @__PURE__ */ a3("span", { class: `ext-wiz-pill ${reverseStatus?.runState === "running" ? "is-ok" : "is-relay"}`, children: [
                      "\u9636\u6BB5 2 \xB7 ",
                      runMeta.label
                    ] })
                  ] }),
                  /* @__PURE__ */ a3("p", { children: [
                    "\u9002\u7528\u4E8E\u5BB6\u7528 Windows / NAT \u8BBE\u5907\u3002\u4E3B\u52A8\u7ECF OpenSSH \u53CD\u5411\u96A7\u9053\u8FDE\u5165\u96F7\u6C60\u4E2D\u8F6C\uFF0C\u4EC5\u5171\u4EAB",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "provider-share" }),
                    " \u76EE\u5F55\uFF0C\u65E0\u9700\u516C\u7F51 IP\u3002"
                  ] })
                ]
              }
            )
          ] }),
          accessMode === "direct" && /* @__PURE__ */ a3($, { children: [
            /* @__PURE__ */ a3("div", { class: "ext-wiz-form-card", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-section-title", children: "1. \u914D\u7F6E\u516C\u7F51\u5916\u90E8\u4F20\u8F93\u8282\u70B9\u53C2\u6570" }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-form-grid", children: [
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u8282\u70B9\u6807\u8BC6\uFF08node_id\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: nodeId,
                      onInput: (e3) => setNodeId(e3.target.value),
                      placeholder: "\u4F8B\u5982 ext-jp-01"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u663E\u793A\u540D\u79F0" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: nodeName,
                      onInput: (e3) => setNodeName(e3.target.value),
                      placeholder: "\u4F8B\u5982 Tokyo Node 01"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u516C\u7F51 IP \u6216\u57DF\u540D\uFF08\u5FC5\u586B\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: publicHost,
                      onInput: (e3) => setPublicHost(e3.target.value),
                      placeholder: "\u4F8B\u5982 203.0.113.20 \u6216 node1.example.com"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "HTTPS \u7AEF\u53E3" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "number",
                      min: 1,
                      max: 65535,
                      class: "ui-input",
                      value: tlsPort,
                      onInput: (e3) => setTlsPort(e3.target.value)
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u533A\u57DF\u4EE3\u7801" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: region,
                      onInput: (e3) => setRegion(e3.target.value),
                      placeholder: "JP / US / HK / SG / CN"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u6570\u636E\u6682\u5B58\u76EE\u5F55" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: dataRoot,
                      onInput: (e3) => setDataRoot(e3.target.value),
                      placeholder: "/srv/fognas-provider"
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-auth-row", children: [
                /* @__PURE__ */ a3("span", { class: "ext-wiz-inline-label", children: "\u51ED\u636E\u6CE8\u5165\u65B9\u5F0F\uFF1A" }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-radio", children: [
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "radio",
                      name: "ext-auth-mode",
                      checked: authMode === "token-stdin",
                      onChange: () => setAuthMode("token-stdin")
                    }
                  ),
                  /* @__PURE__ */ a3("span", { children: "\u5DF2\u6709\u8282\u70B9\u4EE4\u724C\uFF08\u7EC8\u7AEF\u4EA4\u4E92\u8F93\u5165\uFF09" })
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-radio", children: [
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "radio",
                      name: "ext-auth-mode",
                      checked: authMode === "enrollment-key-stdin",
                      onChange: () => setAuthMode("enrollment-key-stdin")
                    }
                  ),
                  /* @__PURE__ */ a3("span", { children: "\u5168\u65B0\u673A\u5668\u6CE8\u518C\uFF08\u6CE8\u518C\u5BC6\u94A5\u4EA4\u4E92\u8F93\u5165\uFF09" })
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-radio", children: [
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "radio",
                      name: "ext-auth-mode",
                      checked: authMode === "reuse-agent",
                      onChange: () => setAuthMode("reuse-agent")
                    }
                  ),
                  /* @__PURE__ */ a3("span", { children: "\u590D\u7528\u672C\u673A\u5DF2\u88C5 Agent \u51ED\u636E" })
                ] })
              ] }),
              /* @__PURE__ */ a3("label", { class: "ext-wiz-checkbox", children: [
                /* @__PURE__ */ a3(
                  "input",
                  {
                    type: "checkbox",
                    checked: allowUpload,
                    onChange: (e3) => setAllowUpload(e3.target.checked)
                  }
                ),
                /* @__PURE__ */ a3("span", { children: [
                  "\u5141\u8BB8\u56FD\u5185 / \u81EA\u5EFA\u5BB6\u7528\u8282\u70B9\u53C2\u4E0E\u4E09\u8282\u70B9\u5E76\u884C\u76F4\u4F20\uFF08\u5B89\u88C5\u5B8C\u6210\u540E\u7531\u7BA1\u7406\u5458\u6DFB\u52A0 ",
                  /* @__PURE__ */ a3("code", { children: "upload_provider" }),
                  "\uFF0C\u56FD\u5185\u8282\u70B9\u53E6\u9700 ",
                  /* @__PURE__ */ a3("code", { children: "allow_cn_egress" }),
                  "\uFF09"
                ] })
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "ext-wiz-cmd-card", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-cmd-head", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-section-title", style: { marginBottom: 0 }, children: "2. \u5728\u76EE\u6807 Linux \u673A\u5668\u4E0A\u6267\u884C\u4E00\u952E\u90E8\u7F72\u547D\u4EE4" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-btn-blue",
                    onClick: () => copyText(installCmd, "\u5B89\u88C5\u547D\u4EE4\u5DF2\u590D\u5236\u5230\u526A\u8D34\u677F"),
                    children: "\u590D\u5236\u547D\u4EE4"
                  }
                )
              ] }),
              /* @__PURE__ */ a3("pre", { class: "ext-wiz-cmd-pre", children: /* @__PURE__ */ a3("code", { children: installCmd }) }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-steps-list", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-step", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-step-num", children: "1" }),
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("strong", { children: "\u5148\u6CE8\u518C\u8282\u70B9\u5E76\u52A0\u5165 storage \u8D44\u6E90\u6C60" }),
                    "\uFF1A",
                    readiness?.supported && readiness.storagePools.length > 0 ? /* @__PURE__ */ a3($, { children: [
                      "\u5728\u63A7\u5236\u9762\u786E\u8BA4 ",
                      /* @__PURE__ */ a3("code", { children: nodeId.trim() || "ext-node-01" }),
                      " \u7684\u516C\u7F51 IP \u5DF2\u767B\u8BB0\u5E76\u52A0\u5165\u5B58\u50A8\u6C60\uFF08\u5F53\u524D\u6C60\uFF1A",
                      readiness.storagePools.map((p3) => /* @__PURE__ */ a3("code", { style: { marginLeft: "6px" }, children: [
                        p3.poolId,
                        "\uFF08",
                        p3.memberCount,
                        " \u53F0\uFF09"
                      ] }, p3.poolId)),
                      "\uFF09\u3002"
                    ] }) : /* @__PURE__ */ a3($, { children: "\u5728\u63A7\u5236\u9762\u767B\u8BB0\u8282\u70B9\u516C\u7F51 IP \u5E76\u52A0\u5165\u542F\u7528\u4E2D\u7684 storage \u8D44\u6E90\u6C60\uFF0C\u518D\u6267\u884C\u4E0B\u65B9\u4E00\u952E\u90E8\u7F72\u547D\u4EE4\u3002" })
                  ] })
                ] }),
                /* @__PURE__ */ a3("div", { class: "ext-wiz-step", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-step-num", children: "2" }),
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("strong", { children: "\u81EA\u52A8\u7B7E\u53D1\u79C1\u6709 CA \u8BC1\u4E66\u5E76\u96F6 root \u8FD0\u884C" }),
                    "\uFF1A\u811A\u672C\u5728\u672C\u673A\u751F\u6210 ECDSA P-256 \u79C1\u94A5\u4E0E CSR\uFF0C\u81EA\u52A8\u5411",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "/api/nodes/self/provider-certificate" }),
                    " \u7533\u8BF7\u79C1\u6709 CA \u7B7E\u53D1\uFF08\u82E5 CA \u79C1\u94A5\u79BB\u7EBF\u4FDD\u5B58\uFF0C\u53EF\u7528",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "issue_provider_cert.py" }),
                    " \u79BB\u7EBF\u7B7E\u53D1\u5E76\u901A\u8FC7 ",
                    /* @__PURE__ */ a3("code", { children: "--cert/--key" }),
                    " \u4F20\u5165\uFF09\uFF0C\u968F\u540E\u4EE5\u9694\u79BB\u4F4E\u6743\u9650\u8D26\u53F7",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "fognas-provider" }),
                    " \u4E0E ",
                    /* @__PURE__ */ a3("code", { children: "fognas-tls" }),
                    " \u542F\u52A8\u53CC\u670D\u52A1\u5E76\u653E\u884C TCP ",
                    /* @__PURE__ */ a3("code", { children: tlsPort || "18444" }),
                    "\u3002"
                  ] })
                ] }),
                /* @__PURE__ */ a3("div", { class: "ext-wiz-step", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-step-num", children: "3" }),
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("strong", { children: "\u6838\u9A8C 4 \u9879\u8C03\u5EA6\u95E8\u7981" }),
                    "\uFF1A\u90E8\u7F72\u5B8C\u6210\u540E\u5207\u5230\u300C\u8282\u70B9\u5C31\u7EEA\u8BCA\u65AD\u300D\u786E\u8BA4 4 \u9879\u5168\u90E8\u7EFF\u706F\uFF1B\u82E5\u9700\u56FD\u5185/\u5BB6\u7528\u8282\u70B9\u53C2\u4E0E\u4E09\u8282\u70B9\u4E0A\u4F20\uFF0C\u8BF7\u7531\u7BA1\u7406\u5458\u5728\u63A7\u5236\u9762\u8865\u6253",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "allow_cn_egress" }),
                    " \u4E0E ",
                    /* @__PURE__ */ a3("code", { children: "upload_provider" }),
                    " \u6807\u7B7E\u3002"
                  ] })
                ] })
              ] })
            ] })
          ] }),
          accessMode === "reverse" && /* @__PURE__ */ a3($, { children: [
            /* @__PURE__ */ a3("div", { class: "ext-wiz-form-card", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-cmd-head", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-section-title", style: { marginBottom: 0 }, children: "1. \u672C\u673A Windows \u53CD\u5411\u4E2D\u7EE7\u5F15\u64CE\u4E0E\u4E13\u7528\u5BC6\u94A5" }),
                /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "6px", flexWrap: "wrap" }, children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      disabled: loadingReverseStatus,
                      onClick: () => void onRefreshReverseStatus(),
                      children: loadingReverseStatus ? "\u68C0\u6D4B\u4E2D..." : "\u5237\u65B0\u72B6\u6001"
                    }
                  ),
                  reverseStatus?.shareDir && /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      onClick: () => void window.fognasDesktop.revealPath(reverseStatus.shareDir),
                      children: "\u6253\u5F00 provider-share"
                    }
                  ),
                  reverseStatus?.files.relayJson && /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: reverseStatus.enabled ? "dv-pill-outline" : "dv-btn-blue",
                      disabled: revBusy,
                      onClick: () => void handleToggleReverse(!reverseStatus.enabled),
                      children: reverseStatus.enabled ? "\u6682\u505C\u4E2D\u7EE7" : "\u542F\u52A8\u4E2D\u7EE7"
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-rev-status-strip", children: [
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.pythonAvailable ? "is-pass" : ""}`, children: [
                  reverseStatus?.pythonAvailable ? "\u2713" : "\u25CB",
                  " ",
                  reverseStatus?.pythonVersion || "Python 3 (py.exe)"
                ] }),
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.sshAvailable ? "is-pass" : ""}`, children: [
                  reverseStatus?.sshAvailable ? "\u2713" : "\u25CB",
                  " Windows OpenSSH"
                ] }),
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.files.privateKey ? "is-pass" : ""}`, children: [
                  reverseStatus?.files.privateKey ? "\u2713" : "\u25CB",
                  " id_ed25519"
                ] }),
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.files.knownHosts ? "is-pass" : ""}`, children: [
                  reverseStatus?.files.knownHosts ? "\u2713" : "\u25CB",
                  " known_hosts"
                ] }),
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.files.nodeToken ? "is-pass" : ""}`, children: [
                  reverseStatus?.files.nodeToken ? "\u2713" : "\u25CB",
                  " node.token"
                ] }),
                /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${reverseStatus?.files.relayJson ? "is-pass" : ""}`, children: [
                  reverseStatus?.files.relayJson ? "\u2713" : "\u25CB",
                  " relay.json"
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-rev-meta-row", children: [
                /* @__PURE__ */ a3("span", { children: [
                  "\u8FD0\u884C\u72B6\u6001\uFF1A",
                  /* @__PURE__ */ a3("strong", { children: runMeta.label })
                ] }),
                /* @__PURE__ */ a3("span", { children: [
                  "\u4E13\u7528\u5171\u4EAB\u76EE\u5F55\uFF1A",
                  /* @__PURE__ */ a3("code", { children: "provider-share" }),
                  "\uFF08",
                  reverseStatus?.shareStats.fileCount ?? 0,
                  " \u4E2A\u6587\u4EF6 \xB7",
                  " ",
                  formatBytes(reverseStatus?.shareStats.totalBytes ?? 0),
                  "\uFF09"
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-rev-key-box", children: [
                /* @__PURE__ */ a3("div", { class: "ext-rev-key-head", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-inline-label", children: "\u672C\u673A\u53CD\u5411\u96A7\u9053\u516C\u94A5\uFF08\u65E0\u6CE8\u91CA\uFF0C\u76F4\u63A5\u4F9B render_reverse_relay.py \u4F7F\u7528\uFF09" }),
                  /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "6px" }, children: reverseStatus?.publicKey ? /* @__PURE__ */ a3($, { children: [
                    /* @__PURE__ */ a3(
                      "button",
                      {
                        type: "button",
                        class: "dv-btn-blue",
                        onClick: () => copyText(reverseStatus.publicKey, "\u65E0\u6CE8\u91CA Ed25519 \u516C\u94A5\u5DF2\u590D\u5236"),
                        children: "\u590D\u5236\u516C\u94A5"
                      }
                    ),
                    /* @__PURE__ */ a3(
                      "button",
                      {
                        type: "button",
                        class: "dv-pill-outline",
                        disabled: revBusy,
                        onClick: () => void handleGenerateKeypair(true),
                        children: "\u91CD\u65B0\u751F\u6210"
                      }
                    )
                  ] }) : /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-btn-blue",
                      disabled: revBusy,
                      onClick: () => void handleGenerateKeypair(false),
                      children: "\u4E00\u952E\u751F\u6210 Ed25519 \u5BC6\u94A5"
                    }
                  ) })
                ] }),
                /* @__PURE__ */ a3("code", { class: "ext-rev-key-code", children: reverseStatus?.publicKey || "\u5C1A\u672A\u751F\u6210\u672C\u673A Ed25519 \u5BC6\u94A5\uFF0C\u70B9\u51FB\u53F3\u4FA7\u6309\u94AE\u5C06\u81EA\u52A8\u521B\u5EFA\u5E76\u9501\u5B9A\u79C1\u94A5\u6743\u9650\u4E3A\u4EC5\u5F53\u524D\u7528\u6237\u53EF\u8BFB\u3002" })
              ] }),
              reverseStatus?.lastError && /* @__PURE__ */ a3("div", { class: "ext-wiz-notice", children: [
                "\u6700\u8FD1\u5F02\u5E38\uFF1A",
                reverseStatus.lastError
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "ext-wiz-form-card", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-section-title", children: "2. \u586B\u5199 OpenSSH \u53CD\u5411\u4E2D\u7EE7\u53C2\u6570\uFF08\u81EA\u52A8\u5199\u5165 provider-relay\uFF09" }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-form-grid", children: [
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u53CD\u5411\u8282\u70B9\u6807\u8BC6\uFF08node_id\uFF0C\u5C0F\u5199\u5B57\u6BCD\u5F00\u5934\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: revNodeId,
                      onInput: (e3) => {
                        const val = e3.target.value;
                        setRevNodeId(val);
                        if (!revUserTouched) setRevSshUser(suggestReverseRelayUser(val));
                      },
                      placeholder: "\u4F8B\u5982 home-win-01"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u4E2D\u7EE7 HTTPS \u57DF\u540D\uFF08relay_origin\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: revOrigin,
                      onInput: (e3) => {
                        const val = e3.target.value;
                        setRevOrigin(val);
                        const inferredHost = val.trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, "");
                        if (inferredHost && !revSshHost) setRevSshHost(inferredHost);
                      },
                      placeholder: "https://nas.fogidc.com"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u4E2D\u7EE7 SSH \u57DF\u540D\uFF08ssh_host\uFF0C\u987B\u4E3A\u57DF\u540D\u4E0D\u53EF\u586B\u88F8 IP\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: revSshHost,
                      onInput: (e3) => setRevSshHost(e3.target.value),
                      placeholder: "nas.fogidc.com"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u4E13\u7528\u53CD\u5411\u8F6C\u53D1\u8D26\u53F7\uFF08fog-r-*\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "text",
                      class: "ui-input",
                      value: revSshUser,
                      onInput: (e3) => {
                        setRevUserTouched(true);
                        setRevSshUser(e3.target.value);
                      },
                      placeholder: "fog-r-win01"
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u4E2D\u7EE7 SSH \u7AEF\u53E3\uFF08ssh_port\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "number",
                      min: 1,
                      max: 65535,
                      class: "ui-input",
                      value: revSshPort,
                      onInput: (e3) => setRevSshPort(e3.target.value)
                    }
                  )
                ] }),
                /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                  /* @__PURE__ */ a3("span", { children: "\u8FDC\u7AEF\u56DE\u73AF\u76D1\u542C\u7AEF\u53E3\uFF08\u907F\u5F00\u7FA4\u6656 34179\u201334183\uFF09" }),
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "number",
                      min: 1024,
                      max: 65535,
                      class: "ui-input",
                      value: revRemotePort,
                      onInput: (e3) => setRevRemotePort(e3.target.value)
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("label", { class: "ext-wiz-field", children: [
                /* @__PURE__ */ a3("span", { children: [
                  "\u4E2D\u7EE7\u670D\u52A1\u5668\u4E3B\u673A\u516C\u94A5\uFF08known_hosts",
                  reverseStatus?.files.knownHosts ? " \xB7 \u5DF2\u4FDD\u5B58\uFF0C\u7559\u7A7A\u5219\u6CBF\u7528\u73B0\u6709\u6587\u4EF6" : " \xB7 \u5FC5\u586B\uFF0C\u683C\u5F0F\uFF1A<\u57DF\u540D> ssh-ed25519 AAAA...",
                  "\uFF09"
                ] }),
                /* @__PURE__ */ a3(
                  "textarea",
                  {
                    class: "ui-input ext-rev-textarea",
                    rows: 2,
                    value: revKnownHosts,
                    onInput: (e3) => setRevKnownHosts(e3.target.value),
                    placeholder: "nas.fogidc.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI..."
                  }
                )
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-rev-token-row", children: [
                /* @__PURE__ */ a3("label", { class: "ext-wiz-checkbox", children: [
                  /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "checkbox",
                      checked: revUseDaemonToken,
                      onChange: (e3) => setRevUseDaemonToken(e3.target.checked)
                    }
                  ),
                  /* @__PURE__ */ a3("span", { children: "\u590D\u7528\u5F53\u524D\u684C\u9762\u7AEF\u5DF2\u7ED1\u5B9A\u7684\u8282\u70B9\u4EE4\u724C\uFF08\u5199\u5165 node.token \u5E76\u4EC5\u9650\u672C\u7528\u6237\u53EF\u8BFB\uFF09" })
                ] }),
                !revUseDaemonToken && /* @__PURE__ */ a3(
                  "input",
                  {
                    type: "password",
                    class: "ui-input",
                    value: revNodeToken,
                    onInput: (e3) => setRevNodeToken(e3.target.value),
                    placeholder: reverseStatus?.files.nodeToken ? "\u7559\u7A7A\u5219\u4FDD\u7559\u73B0\u6709 node.token\uFF0C\u6216\u8F93\u5165\u65B0\u7684\u53CD\u5411\u8282\u70B9\u4EE4\u724C" : "\u7C98\u8D34\u8BE5\u53CD\u5411\u4E2D\u7EE7\u8282\u70B9\u5BF9\u5E94\u7684 node.token"
                  }
                )
              ] }),
              revFormError && /* @__PURE__ */ a3("div", { class: "ext-wiz-notice", children: revFormError }),
              /* @__PURE__ */ a3("div", { class: "ext-rev-actions", children: [
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-btn-blue",
                    disabled: revBusy,
                    onClick: () => void handleSaveReverseConfig(true),
                    children: revBusy ? "\u4FDD\u5B58\u4E2D..." : "\u4FDD\u5B58\u914D\u7F6E\u5E76\u542F\u52A8\u53CD\u5411\u4E2D\u7EE7"
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    disabled: revBusy,
                    onClick: () => void handleSaveReverseConfig(false),
                    children: "\u4EC5\u4FDD\u5B58\u914D\u7F6E\uFF08\u6682\u4E0D\u542F\u52A8\uFF09"
                  }
                )
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "ext-wiz-cmd-card", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-cmd-head", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-section-title", style: { marginBottom: 0 }, children: "3. \u4E2D\u8F6C\u8282\u70B9\u670D\u52A1\u7AEF\u914D\u7F6E\uFF08render_reverse_relay.py \u540D\u5355 JSON\uFF09" }),
                /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", alignItems: "center" }, children: [
                  /* @__PURE__ */ a3("label", { class: "ext-wiz-checkbox", style: { margin: 0 }, children: [
                    /* @__PURE__ */ a3(
                      "input",
                      {
                        type: "checkbox",
                        checked: revAllowUpload,
                        onChange: (e3) => setRevAllowUpload(e3.target.checked)
                      }
                    ),
                    /* @__PURE__ */ a3("span", { children: "\u5141\u8BB8\u4F5C\u4E3A\u4E0A\u4F20\u76EE\u6807" })
                  ] }),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      onClick: () => copyText(rosterJson, "\u4E2D\u8F6C\u540D\u5355 JSON \u5DF2\u590D\u5236\u5230\u526A\u8D34\u677F"),
                      children: "\u590D\u5236\u540D\u5355 JSON"
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("pre", { class: "ext-wiz-cmd-pre", children: /* @__PURE__ */ a3("code", { children: rosterJson }) }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-steps-list", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-step", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-step-num", children: "1" }),
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("strong", { children: "\u6E32\u67D3\u4E2D\u8F6C\u914D\u7F6E" }),
                    "\uFF1A\u5728\u4ED3\u5E93\u6267\u884C",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "python scripts/render_reverse_relay.py roster.json outdir" }),
                    "\uFF0C\u5C06\u751F\u6210\u7684",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "sshd-fognas-reverse.conf" }),
                    "\u3001",
                    /* @__PURE__ */ a3("code", { children: [
                      "authorized_keys/",
                      revSshUser || "fog-r-..."
                    ] }),
                    " \u4E0E",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "nginx-fognas-reverse.conf" }),
                    " \u90E8\u7F72\u5230\u96F7\u6C60\u4E2D\u8F6C\u673A\uFF08\u56FD\u5185 4H8G\uFF09\u3002"
                  ] })
                ] }),
                /* @__PURE__ */ a3("div", { class: "ext-wiz-step", children: [
                  /* @__PURE__ */ a3("span", { class: "ext-wiz-step-num", children: "2" }),
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("strong", { children: "\u63A7\u5236\u9762\u653E\u884C" }),
                    "\uFF1A\u786E\u8BA4\u63A7\u5236\u9762\u914D\u7F6E\u4E86",
                    " ",
                    /* @__PURE__ */ a3("code", { children: [
                      "CP_DATA_PLANE_REVERSE_RELAY_ORIGIN=",
                      revOrigin || "https://nas.fogidc.com"
                    ] }),
                    "\uFF0C\u5E76\u4E3A",
                    " ",
                    /* @__PURE__ */ a3("code", { children: revNodeId || "home-win-01" }),
                    " \u6253\u4E0A ",
                    /* @__PURE__ */ a3("code", { children: "reverse_relay" }),
                    "\uFF08\u56FD\u5185\u53E6\u52A0",
                    " ",
                    /* @__PURE__ */ a3("code", { children: "allow_cn_egress" }),
                    "\uFF09\u6807\u7B7E\u540E\u52A0\u5165\u542F\u7528\u7684 ",
                    /* @__PURE__ */ a3("code", { children: "storage" }),
                    " \u8D44\u6E90\u6C60\u3002"
                  ] })
                ] })
              ] }),
              reverseStatus && reverseStatus.recentLogs.length > 0 && /* @__PURE__ */ a3("div", { class: "ext-rev-log-box", children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-inline-label", style: { marginBottom: "4px" }, children: "\u6700\u8FD1\u53CD\u5411\u4E2D\u7EE7\u65E5\u5FD7" }),
                /* @__PURE__ */ a3("pre", { class: "ext-wiz-cmd-pre ext-rev-log-pre", children: /* @__PURE__ */ a3("code", { children: reverseStatus.recentLogs.slice(-8).join("\n") }) })
              ] })
            ] })
          ] })
        ] }),
        activeTab === "readiness" && /* @__PURE__ */ a3("div", { class: "ext-wiz-body", children: [
          /* @__PURE__ */ a3("div", { class: "ext-wiz-diag-bar", children: [
            /* @__PURE__ */ a3("div", { class: "ext-wiz-diag-stats", children: [
              /* @__PURE__ */ a3("div", { class: "ext-wiz-stat", children: [
                /* @__PURE__ */ a3("span", { children: "\u5916\u90E8\u4F20\u8F93\u8282\u70B9" }),
                /* @__PURE__ */ a3("strong", { children: readiness?.summary.totalProviders ?? 0 })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-stat", children: [
                /* @__PURE__ */ a3("span", { children: "\u4E0B\u8F7D\u8C03\u5EA6\u5C31\u7EEA" }),
                /* @__PURE__ */ a3("strong", { class: "is-ok", children: readiness?.summary.readyProviders ?? 0 })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-stat", children: [
                /* @__PURE__ */ a3("span", { children: "\u76F4\u4F20\u4E0A\u4F20\u5C31\u7EEA" }),
                /* @__PURE__ */ a3("strong", { children: readiness?.summary.uploadReadyProviders ?? 0 })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-stat", children: [
                /* @__PURE__ */ a3("span", { children: "\u53CD\u5411\u4E2D\u7EE7\u8282\u70B9" }),
                /* @__PURE__ */ a3("strong", { children: readiness?.summary.reverseRelayProviders ?? 0 })
              ] }),
              /* @__PURE__ */ a3("div", { class: "ext-wiz-stat", children: [
                /* @__PURE__ */ a3("span", { children: "\u5F85\u5165\u6C60 / \u5F85\u9A8C\u8BC1" }),
                /* @__PURE__ */ a3("strong", { class: (readiness?.summary.unauthorizedProviders || 0) + (readiness?.summary.unverifiedProviders || 0) > 0 ? "is-warn" : "", children: [
                  readiness?.summary.unauthorizedProviders ?? 0,
                  " / ",
                  readiness?.summary.unverifiedProviders ?? 0
                ] })
              ] })
            ] }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "dv-pill-outline",
                disabled: loadingReadiness,
                onClick: () => void onRefreshReadiness(),
                children: loadingReadiness ? "\u68C0\u6D4B\u4E2D..." : "\u5237\u65B0\u8BCA\u65AD"
              }
            )
          ] }),
          readiness?.supported && /* @__PURE__ */ a3("div", { class: "ext-rev-origin-bar", children: [
            /* @__PURE__ */ a3("span", { children: [
              "\u53CD\u5411\u4E2D\u7EE7\u5165\u53E3\uFF08",
              /* @__PURE__ */ a3("code", { children: "CP_DATA_PLANE_REVERSE_RELAY_ORIGIN" }),
              "\uFF09\uFF1A",
              /* @__PURE__ */ a3("strong", { children: readiness.reverseRelayOrigin || "\u63A7\u5236\u9762\u672A\u914D\u7F6E" })
            ] }),
            /* @__PURE__ */ a3("span", { children: [
              "\u516C\u7F51\u76F4\u8FDE\u9ED8\u8BA4\u7AEF\u53E3\uFF1A",
              /* @__PURE__ */ a3("strong", { children: readiness.defaultTlsPort })
            ] })
          ] }),
          readiness?.error && /* @__PURE__ */ a3("div", { class: "ext-wiz-notice", children: readiness.error }),
          readiness?.supported && readiness.nodes.length === 0 && /* @__PURE__ */ a3("div", { class: "dv-backup-empty", children: "\u5F53\u524D\u63A7\u5236\u9762\u5C1A\u672A\u53D1\u73B0\u5916\u90E8\u4F20\u8F93\u8282\u70B9\uFF08role=provider\uFF09\u3002\u8BF7\u5207\u56DE\u300C\u63A5\u5165\u914D\u7F6E\u300D\u90E8\u7F72\u7B2C\u4E00\u53F0\u516C\u7F51\u76F4\u8FDE\u6216 OpenSSH \u53CD\u5411\u4E2D\u7EE7\u8282\u70B9\u3002" }),
          readiness?.supported && readiness.nodes.length > 0 && /* @__PURE__ */ a3("div", { class: "ext-wiz-node-list", children: readiness.nodes.map((node) => /* @__PURE__ */ a3(
            "div",
            {
              class: `ext-wiz-node-row ${node.readyForDownload ? "is-ready" : "is-pending"}`,
              children: [
                /* @__PURE__ */ a3("div", { class: "ext-wiz-node-main", children: [
                  /* @__PURE__ */ a3("div", { class: "ext-wiz-node-title", children: [
                    /* @__PURE__ */ a3("strong", { children: node.name }),
                    /* @__PURE__ */ a3("code", { children: node.nodeId }),
                    /* @__PURE__ */ a3("span", { class: "hm-pill-mini", children: node.region }),
                    /* @__PURE__ */ a3("span", { class: "hm-pill-mini", children: [
                      "L",
                      node.tier
                    ] }),
                    node.transportMode === "reverse_relay" ? /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-relay", children: "OpenSSH \u53CD\u5411\u4E2D\u7EE7" }) : /* @__PURE__ */ a3("span", { class: "hm-pill-mini", children: "\u516C\u7F51\u76F4\u8FDE" }),
                    node.uploadCandidate && /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-ok", children: "\u53EF\u76F4\u4F20\u4E0A\u4F20" })
                  ] }),
                  /* @__PURE__ */ a3("div", { class: "ext-wiz-node-sub", children: [
                    node.endpointBase || (node.hasHttpsEndpoint ? node.transportMode === "reverse_relay" ? "\u53CD\u5411\u4E2D\u7EE7 HTTPS \u5165\u53E3\u5DF2\u5C31\u7EEA\uFF08\u975E\u7BA1\u7406\u5458\u89C6\u56FE\u5DF2\u8131\u654F\uFF09" : "HTTPS \u5165\u53E3\u5DF2\u5C31\u7EEA\uFF08\u975E\u7BA1\u7406\u5458\u89C6\u56FE\u5DF2\u8131\u654F IP\uFF09" : "\u672A\u914D\u7F6E HTTPS \u5165\u53E3"),
                    " ",
                    "\xB7 ",
                    node.lastSeenAt,
                    node.poolIds.length > 0 && ` \xB7 \u8D44\u6E90\u6C60\uFF1A${node.poolIds.join(", ")}`
                  ] }),
                  node.blockingReasons.length > 0 && /* @__PURE__ */ a3("div", { class: "ext-wiz-reasons", children: node.blockingReasons.map((reason, idx) => /* @__PURE__ */ a3("span", { class: "ext-wiz-reason-chip", children: reason }, idx)) })
                ] }),
                /* @__PURE__ */ a3("div", { class: "ext-wiz-gates", "aria-label": "4\u9879\u8C03\u5EA6\u95E8\u7981", children: [
                  /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${node.heartbeatOnline ? "is-pass" : ""}`, children: [
                    node.heartbeatOnline ? "\u2713" : "\u25CB",
                    " \u5FC3\u8DF3"
                  ] }),
                  /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${node.storagePoolAuthorized ? "is-pass" : ""}`, children: [
                    node.storagePoolAuthorized ? "\u2713" : "\u25CB",
                    " \u5B58\u50A8\u6C60"
                  ] }),
                  /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${node.dataPlaneHealthy ? "is-pass" : ""}`, children: [
                    node.dataPlaneHealthy ? "\u2713" : "\u25CB",
                    " \u6570\u636E\u9762"
                  ] }),
                  /* @__PURE__ */ a3("span", { class: `ext-wiz-gate ${node.providerVerifiedUp ? "is-pass" : ""}`, children: [
                    node.providerVerifiedUp ? "\u2713" : "\u25CB",
                    " \u5DF2\u9A8C\u8BC1"
                  ] })
                ] })
              ]
            },
            node.nodeId
          )) })
        ] })
      ] })
    }
  );
}

// src/desktop/renderer/DevicesView.tsx
function formatStorageGb2(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${Math.round(gb)} GB`;
}
function storageUsedPct2(freeGb, totalGb) {
  if (!totalGb || freeGb === void 0 || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((totalGb - freeGb) / totalGb * 100)));
}
function deviceKindLabel2(kind) {
  if (kind === "nas") return "\u7FA4\u6656 / \u79C1\u6709 NAS";
  if (kind === "macos") return "macOS \u5BA2\u6237\u7AEF";
  if (kind === "windows") return "Windows \u5BA2\u6237\u7AEF";
  return "Linux \u8282\u70B9";
}
function reverseStateBadge(status) {
  if (!status || !status.supported) return { text: "\u9636\u6BB5 2 \xB7 OpenSSH \u53CD\u5411\u4E2D\u7EE7", ok: false };
  if (status.runState === "running") return { text: "\u9636\u6BB5 2 \xB7 \u672C\u673A\u53CD\u5411\u4E2D\u7EE7\u8FD0\u884C\u4E2D", ok: true };
  if (status.runState === "disabled") return { text: "\u9636\u6BB5 2 \xB7 \u672C\u673A\u53CD\u5411\u4E2D\u7EE7\u5DF2\u6682\u505C", ok: false };
  if (status.runState === "error") return { text: "\u9636\u6BB5 2 \xB7 \u672C\u673A\u53CD\u5411\u4E2D\u7EE7\u5F85\u68C0\u67E5", ok: false };
  return { text: "\u9636\u6BB5 2 \xB7 OpenSSH \u53CD\u5411\u4E2D\u7EE7", ok: false };
}
function HardwareEmblem({ kind }) {
  if (kind === "nas") {
    return /* @__PURE__ */ a3("div", { class: "dt-hw-emblem is-nas", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
      /* @__PURE__ */ a3("rect", { x: "3", y: "3.5", width: "18", height: "6.5", rx: "1.8" }),
      /* @__PURE__ */ a3("rect", { x: "3", y: "14", width: "18", height: "6.5", rx: "1.8" }),
      /* @__PURE__ */ a3("circle", { cx: "7", cy: "6.75", r: "1.1", fill: "currentColor", stroke: "none" }),
      /* @__PURE__ */ a3("circle", { cx: "7", cy: "17.25", r: "1.1", fill: "currentColor", stroke: "none" }),
      /* @__PURE__ */ a3("path", { d: "M11.5 6.75h6M11.5 17.25h6", "stroke-linecap": "round" })
    ] }) });
  }
  if (kind === "macos") {
    return /* @__PURE__ */ a3("div", { class: "dt-hw-emblem is-mac", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
      /* @__PURE__ */ a3("rect", { x: "3.5", y: "4.5", width: "17", height: "11.5", rx: "2" }),
      /* @__PURE__ */ a3("path", { d: "M2 19.5h20", "stroke-linecap": "round" })
    ] }) });
  }
  return /* @__PURE__ */ a3("div", { class: "dt-hw-emblem is-win", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
    /* @__PURE__ */ a3("rect", { x: "3", y: "4", width: "18", height: "12", rx: "2" }),
    /* @__PURE__ */ a3("path", { d: "M8.5 20h7M12 16v4", "stroke-linecap": "round" })
  ] }) });
}
function DevicesView({
  health,
  meshDevices,
  defaultTargetDevice,
  visibleDriveFiles,
  onSyncWorkspace,
  onOpenAddDevice,
  onQuickUpload,
  onSetDefaultTarget,
  onNavigateDrive,
  onToast
}) {
  const onlineCount = meshDevices.filter((d3) => d3.online).length;
  const [wizardOpen, setWizardOpen] = d2(false);
  const [wizardInitialTab, setWizardInitialTab] = d2("guide");
  const [wizardInitialMode, setWizardInitialMode] = d2("direct");
  const [readiness, setReadiness] = d2(null);
  const [loadingReadiness, setLoadingReadiness] = d2(false);
  const [reverseStatus, setReverseStatus] = d2(null);
  const [loadingReverseStatus, setLoadingReverseStatus] = d2(false);
  const [sshPreviewOpen, setSshPreviewOpen] = d2(false);
  const refreshReadiness = b(async () => {
    if (!window.fognasDesktop?.getExternalNodesReadiness) return;
    setLoadingReadiness(true);
    try {
      const snap = await window.fognasDesktop.getExternalNodesReadiness();
      setReadiness(snap);
    } catch {
    } finally {
      setLoadingReadiness(false);
    }
  }, []);
  const refreshReverseStatus = b(async () => {
    if (!window.fognasDesktop?.getReverseProviderStatus) return;
    setLoadingReverseStatus(true);
    try {
      const st = await window.fognasDesktop.getReverseProviderStatus();
      setReverseStatus(st);
    } catch {
    } finally {
      setLoadingReverseStatus(false);
    }
  }, []);
  A2(() => {
    void refreshReadiness();
    void refreshReverseStatus();
  }, [refreshReadiness, refreshReverseStatus]);
  const openWizard = (tab, mode = "direct") => {
    setWizardInitialTab(tab);
    setWizardInitialMode(mode);
    setWizardOpen(true);
    void refreshReadiness();
    void refreshReverseStatus();
  };
  const nasSshConfig = w2(() => buildNasSshJumpConfig(), []);
  const copyNasSshConfig = () => {
    try {
      window.fognasDesktop.writeClipboard(nasSshConfig);
      onToast?.("ok", "\u7FA4\u6656 SSH \u8DF3\u677F\u914D\u7F6E\uFF08fognas-sa6400-cn / us\uFF09\u5DF2\u590D\u5236\u5230\u526A\u8D34\u677F");
    } catch {
      onToast?.("err", "\u590D\u5236\u5931\u8D25\uFF0C\u8BF7\u5C55\u5F00\u540E\u624B\u52A8\u590D\u5236");
    }
  };
  const fileStatsByLabel = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const f4 of visibleDriveFiles) {
      const cur = map.get(f4.storedOnLabel) || { count: 0, bytes: 0 };
      cur.count += 1;
      cur.bytes += f4.sizeBytes || 0;
      map.set(f4.storedOnLabel, cur);
    }
    return map;
  }, [visibleDriveFiles]);
  const revBadge = reverseStateBadge(reverseStatus);
  return /* @__PURE__ */ a3("section", { class: "stage-view dt-page-stack", children: [
    /* @__PURE__ */ a3("div", { class: "section-head", style: { marginTop: 0 }, children: [
      /* @__PURE__ */ a3("div", { children: [
        /* @__PURE__ */ a3("h2", { children: "\u5DF2\u6CE8\u518C\u8BBE\u5907\u4E92\u8054" }),
        /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: "\u540C\u4E00\u8D26\u53F7\u4E0B\u6CE8\u518C\u7684 NAS\u3001Windows \u4E0E macOS \u81EA\u52A8\u7EC4\u5EFA\u79C1\u6709\u52A0\u901F\u76F4\u8FDE\u7F51\u7EDC\uFF0C\u652F\u6301\u4E00\u952E\u4E92\u4F20\u4E0E\u5207\u6362\u9ED8\u8BA4\u5B58\u5165\u5E93\u3002" })
      ] }),
      /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", alignItems: "center", flexWrap: "wrap" }, children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline",
            onClick: () => {
              void onSyncWorkspace();
              void refreshReadiness();
              void refreshReverseStatus();
            },
            children: "\u5237\u65B0\u8BBE\u5907\u72B6\u6001"
          }
        ),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => openWizard("guide", "reverse"), children: "+ \u63A5\u5165\u5916\u90E8\u4F20\u8F93\u8282\u70B9" }),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: onOpenAddDevice, children: "+ \u7ED1\u5B9A / \u6CE8\u518C\u65B0\u8BBE\u5907" })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "dt-mesh-strip", children: [
      /* @__PURE__ */ a3("div", { class: "dt-mesh-item", children: [
        /* @__PURE__ */ a3("span", { class: "dt-mesh-label", children: "\u5728\u7EBF\u8BBE\u5907" }),
        /* @__PURE__ */ a3("strong", { class: "dt-mesh-val", children: [
          /* @__PURE__ */ a3("span", { class: `status-dot ${onlineCount > 0 ? "dot-ok" : "dot-idle"}` }),
          onlineCount,
          " / ",
          meshDevices.length,
          " \u53F0"
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-mesh-item", children: [
        /* @__PURE__ */ a3("span", { class: "dt-mesh-label", children: "\u9ED8\u8BA4\u5B58\u5165\u76EE\u6807" }),
        /* @__PURE__ */ a3("strong", { class: "dt-mesh-val", children: defaultTargetDevice.name })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-mesh-item", children: [
        /* @__PURE__ */ a3("span", { class: "dt-mesh-label", children: "\u5F53\u524D\u8282\u70B9\u6807\u8BC6" }),
        /* @__PURE__ */ a3("code", { class: "dt-mesh-code", children: health?.nodeId || "\u672A\u7ED1\u5B9A" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-mesh-item", children: [
        /* @__PURE__ */ a3("span", { class: "dt-mesh-label", children: "\u63A7\u5236\u9762\u63A5\u5165" }),
        /* @__PURE__ */ a3("code", { class: "dt-mesh-code", children: health?.controlUrl || "--" })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "device-grid", children: meshDevices.map((dev) => {
      const pct = storageUsedPct2(dev.storageFreeGb, dev.storageTotalGb);
      const stored = fileStatsByLabel.get(dev.name);
      return /* @__PURE__ */ a3("div", { class: `panel-card device-card dt-device-card ${dev.isDefaultTarget ? "is-default" : ""}`, children: [
        /* @__PURE__ */ a3("div", { class: "device-card-head", children: [
          /* @__PURE__ */ a3(HardwareEmblem, { kind: dev.kind }),
          /* @__PURE__ */ a3("div", { style: { flex: 1, minWidth: 0 }, children: [
            /* @__PURE__ */ a3("div", { class: "device-title", children: [
              /* @__PURE__ */ a3("span", { style: { overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }, children: dev.name }),
              dev.isCurrentDevice && /* @__PURE__ */ a3("span", { class: "current-chip", children: "\u672C\u673A" })
            ] }),
            /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "3px" }, children: [
              /* @__PURE__ */ a3("span", { class: `inline-dot ${dev.online ? "is-on" : ""}` }),
              dev.lastSeenAt,
              " \xB7 ",
              deviceKindLabel2(dev.kind)
            ] })
          ] }),
          dev.isDefaultTarget && /* @__PURE__ */ a3("span", { class: "default-chip", children: "\u9ED8\u8BA4\u5B58\u5165" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-dev-meta-chips", children: [
          /* @__PURE__ */ a3("span", { class: "dv-chip-soft", children: [
            "\u8282\u70B9\uFF1A",
            dev.nodeId
          ] }),
          stored && /* @__PURE__ */ a3("span", { class: "dv-chip-soft", children: [
            "\u4E91\u76D8\u5DF2\u5B58 ",
            stored.count,
            " \u4E2A\u6587\u4EF6\uFF08",
            formatBytes(stored.bytes),
            "\uFF09"
          ] })
        ] }),
        dev.storageTotalGb && dev.storageFreeGb !== void 0 && /* @__PURE__ */ a3("div", { class: "device-storage", children: [
          /* @__PURE__ */ a3("div", { class: "storage-meta", children: [
            /* @__PURE__ */ a3("span", { children: [
              "\u53EF\u7528\u7A7A\u95F4\uFF08\u5DF2\u7528 ",
              pct,
              "%\uFF09"
            ] }),
            /* @__PURE__ */ a3("span", { children: [
              formatStorageGb2(dev.storageFreeGb),
              " / ",
              formatStorageGb2(dev.storageTotalGb)
            ] })
          ] }),
          /* @__PURE__ */ a3("div", { class: "nas-mini-bar", children: /* @__PURE__ */ a3("div", { class: "nas-mini-fill", style: { width: `${pct}%` } }) })
        ] }),
        /* @__PURE__ */ a3("div", { class: "device-actions", children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: dev.isCurrentDevice ? "dv-pill-outline" : "dv-btn-blue",
              onClick: () => {
                if (dev.isCurrentDevice) onNavigateDrive();
                else onQuickUpload(dev.nodeId, dev.name);
              },
              children: dev.isCurrentDevice ? "\u8FDB\u5165\u4E91\u76D8\u62C9\u53D6\u5230\u672C\u673A" : "\u4F20\u6587\u4EF6\u7ED9\u6B64\u8BBE\u5907"
            }
          ),
          !dev.isDefaultTarget && /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => onSetDefaultTarget(dev),
              children: "\u8BBE\u4E3A\u9ED8\u8BA4\u5B58\u5165"
            }
          )
        ] })
      ] }, dev.nodeId);
    }) }),
    /* @__PURE__ */ a3("div", { class: "panel-card ext-wiz-banner", children: [
      /* @__PURE__ */ a3("div", { class: "ext-wiz-banner-left", children: [
        /* @__PURE__ */ a3("div", { class: "ext-wiz-banner-title", children: [
          /* @__PURE__ */ a3("strong", { children: "\u5916\u90E8\u4F20\u8F93\u8282\u70B9\u8C03\u5EA6\u6C60" }),
          /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-ok", children: "\u9636\u6BB5 1 \xB7 \u516C\u7F51\u76F4\u8FDE" }),
          /* @__PURE__ */ a3("span", { class: `ext-wiz-pill ${revBadge.ok ? "is-ok" : "is-relay"}`, children: revBadge.text }),
          /* @__PURE__ */ a3("span", { class: "ext-wiz-pill", children: "\u96F6 Tailscale" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "4px" }, children: readiness?.supported ? /* @__PURE__ */ a3($, { children: [
          "\u5DF2\u53D1\u73B0 ",
          readiness.summary.totalProviders,
          " \u53F0\u5916\u90E8\u4F20\u8F93\u8282\u70B9 \xB7 \u4E0B\u8F7D\u5C31\u7EEA",
          " ",
          /* @__PURE__ */ a3("strong", { children: readiness.summary.readyProviders }),
          " \u53F0 \xB7 \u5E76\u884C\u76F4\u4F20\u5C31\u7EEA",
          " ",
          /* @__PURE__ */ a3("strong", { children: readiness.summary.uploadReadyProviders }),
          " \u53F0",
          readiness.summary.reverseRelayProviders > 0 && /* @__PURE__ */ a3($, { children: [
            " \xB7 \u53CD\u5411\u4E2D\u7EE7 ",
            /* @__PURE__ */ a3("strong", { children: readiness.summary.reverseRelayProviders }),
            " \u53F0"
          ] }),
          readiness.summary.unauthorizedProviders + readiness.summary.unverifiedProviders > 0 && ` \xB7 ${readiness.summary.unauthorizedProviders} \u53F0\u5F85\u5165\u6C60\uFF0C${readiness.summary.unverifiedProviders} \u53F0\u5F85\u76EE\u5F55\u9A8C\u8BC1`
        ] }) : /* @__PURE__ */ a3($, { children: "\u652F\u6301\u516C\u7F51 VPS \u4E00\u952E\u5165\u6C60\uFF08\u9636\u6BB5 1\uFF09\u4E0E\u65E0\u516C\u7F51 IP Windows \u4E3B\u673A\u901A\u8FC7 OpenSSH \u53CD\u5411\u96A7\u9053\u63A5\u5165\uFF08\u9636\u6BB5 2\uFF09\uFF0C\u5168\u7A0B\u4E0D\u4F9D\u8D56 Tailscale\u3002" }) })
      ] }),
      /* @__PURE__ */ a3("div", { class: "ext-wiz-banner-actions", children: [
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => openWizard("readiness", "direct"), children: "4 \u9879\u5C31\u7EEA\u8BCA\u65AD" }),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => openWizard("guide", "direct"), children: "Linux \u516C\u7F51\u63A5\u5165" }),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: () => openWizard("guide", "reverse"), children: "\u914D\u7F6E\u672C\u673A\u53CD\u5411\u4E2D\u7EE7" })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "panel-card nas-access-card", children: [
      /* @__PURE__ */ a3("div", { class: "nas-access-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "ext-wiz-banner-title", children: [
            /* @__PURE__ */ a3("strong", { children: "\u7FA4\u6656\u72EC\u7ACB\u516C\u7F51\u5165\u53E3\uFF08\u53CC Tunnel + \u96F7\u6C60 WAF\uFF09" }),
            /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-ok", children: "\u516C\u7F51\u4E3B\u5907\u81EA\u52A8\u5207\u6362\u5DF2\u9A8C\u6536" }),
            /* @__PURE__ */ a3("span", { class: "ext-wiz-pill is-relay", children: "\u96F6\u8D39\u7528 CNAME \u6545\u969C\u8F6C\u79FB" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "4px" }, children: "\u56FD\u5185\u4E0E\u6D77\u5916\u4E24\u6761\u514D\u8D39 Cloudflare Tunnel \u5404\u81EA\u76F4\u8FDE\u7FA4\u6656\u96F7\u6C60\u6E90\u7AD9\uFF0C\u63A7\u5236\u9762\u6301\u7EED\u63A2\u6D3B\u5E76\u5728\u6545\u969C\u65F6\u81EA\u52A8\u5207\u6362\u4E0E\u56DE\u5207\uFF0C\u4E0E WebDAV \u53CA\u591A\u6E90\u52A0\u901F\u4E0B\u8F7D\u94FE\u8DEF\u5B8C\u5168\u72EC\u7ACB\u3002" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "ext-wiz-banner-actions", children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => void window.fognasDesktop.openExternal("https://nas.fogidc.com/_access/"),
              children: "\u6253\u5F00\u5165\u53E3\u9875"
            }
          ),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => void window.fognasDesktop.openExternal("https://nas.fogidc.com/"),
              children: "\u6253\u5F00 DSM"
            }
          ),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: copyNasSshConfig, children: "\u590D\u5236 SSH \u8DF3\u677F\u914D\u7F6E" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "nas-access-grid", children: [
        /* @__PURE__ */ a3("div", { class: "nas-access-tile", children: [
          /* @__PURE__ */ a3("div", { class: "nas-access-tile-top", children: /* @__PURE__ */ a3("strong", { children: "\u56FD\u5185\u5B81\u6CE2 4H8G \xB7 \u4E3B\u5165\u53E3\uFF08\u4F18\u5148\uFF09" }) }),
          /* @__PURE__ */ a3("div", { class: "nas-access-tile-body", children: [
            "\u7ECF\u514D\u8D39 Tunnel ",
            /* @__PURE__ */ a3("code", { children: "fognas-nas-cn" }),
            " \u51FA\u7AD9\u63A5\u5165 Cloudflare\uFF0C\u72EC\u7ACB\u8FD0\u884C\u96F7\u6C60\u5BA1\u67E5\u3001\u524D\u7F6E\u9A8C\u8BC1\u4E0E ",
            /* @__PURE__ */ a3("code", { children: "/_access/healthz" }),
            " \u63A2\u6D3B\uFF1B\u9A8C\u8BC1\u901A\u8FC7\u540E\u4F7F\u7528\u539F\u7FA4\u6656\u8D26\u53F7\u767B\u5F55 DSM\u3002"
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "nas-access-tile", children: [
          /* @__PURE__ */ a3("div", { class: "nas-access-tile-top", children: /* @__PURE__ */ a3("strong", { children: "\u7F8E\u56FD 2H2G \xB7 \u5907\u7528\u5165\u53E3 & SSH \u8DF3\u677F" }) }),
          /* @__PURE__ */ a3("div", { class: "nas-access-tile-body", children: [
            "\u7ECF\u514D\u8D39 Tunnel ",
            /* @__PURE__ */ a3("code", { children: "fognas-nas-us" }),
            " \u63D0\u4F9B\u81EA\u52A8\u70ED\u5907\uFF0C\u56FD\u5185\u6545\u969C\u65F6\u63A7\u5236\u9762\u81EA\u52A8\u5207\u6D41\u5E76\u5728\u6062\u590D\u540E\u56DE\u5207\u3002\u4E24\u8DEF\u8DF3\u677F\u8D26\u53F7 ",
            /* @__PURE__ */ a3("code", { children: "fog-j-sa6400" }),
            " \u4EC5\u5141\u8BB8\u8F6C\u53D1\u81F3",
            " ",
            /* @__PURE__ */ a3("code", { children: "127.0.0.1:34183" }),
            "\uFF08\u65E0 shell\u3001\u62D2\u7EDD\u8BBF\u95EE DSM \u7AEF\u53E3\uFF09\u3002\u5BFC\u5165\u914D\u7F6E\u540E\u53EF\u8FD0\u884C",
            " ",
            /* @__PURE__ */ a3("code", { children: "ssh fognas-sa6400-cn" }),
            " \u6216 ",
            /* @__PURE__ */ a3("code", { children: "ssh fognas-sa6400-us" }),
            "\u3002",
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "nas-access-inline-link",
                onClick: () => setSshPreviewOpen((v3) => !v3),
                children: sshPreviewOpen ? "\u6536\u8D77 SSH \u914D\u7F6E" : "\u9884\u89C8 SSH \u914D\u7F6E"
              }
            )
          ] })
        ] })
      ] }),
      sshPreviewOpen && /* @__PURE__ */ a3("pre", { class: "ext-wiz-cmd-pre", style: { marginTop: "4px" }, children: /* @__PURE__ */ a3("code", { children: nasSshConfig }) })
    ] }),
    wizardOpen && /* @__PURE__ */ a3(
      ExternalNodeWizardModal,
      {
        controlUrl: health?.controlUrl || "https://v.fogidc.com",
        currentNodeId: health?.nodeId,
        initialTab: wizardInitialTab,
        initialMode: wizardInitialMode,
        readiness,
        loadingReadiness,
        onRefreshReadiness: refreshReadiness,
        reverseStatus,
        loadingReverseStatus,
        onRefreshReverseStatus: refreshReverseStatus,
        onClose: () => setWizardOpen(false),
        onToast
      }
    )
  ] });
}

// src/desktop/renderer/NasView.tsx
function NasView({
  onPathChange,
  onUpload
} = {}) {
  const [path, setPath] = d2("");
  const [listing, setListing] = d2(null);
  const [loading, setLoading] = d2(false);
  const [error, setError] = d2(null);
  const requestSeqRef = T2(0);
  const load = b(async (target) => {
    if (!window.fognasDesktop?.browseNas) {
      setError("\u5F53\u524D\u73AF\u5883\u4E0D\u652F\u6301\u6D4F\u89C8 NAS");
      return;
    }
    const seq = ++requestSeqRef.current;
    setLoading(true);
    setError(null);
    try {
      const result = await window.fognasDesktop.browseNas(target);
      if (seq !== requestSeqRef.current) return;
      setListing(result);
      setPath(result.path);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (seq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, []);
  A2(() => {
    onPathChange?.(path);
  }, [path, onPathChange]);
  A2(() => {
    void load("");
    return () => {
      requestSeqRef.current += 1;
    };
  }, [load]);
  const segments = path ? path.split("/") : [];
  const crumbs = [{ label: "NAS", target: "" }].concat(
    segments.map((name, index) => ({ label: name, target: segments.slice(0, index + 1).join("/") }))
  );
  const entries = listing?.entries ?? [];
  const folders = entries.filter((e3) => e3.kind !== "file").length;
  const files = entries.length - folders;
  const open = (entry) => {
    if (entry.kind !== "file") void load(entry.path);
  };
  return /* @__PURE__ */ a3("div", { class: "nas-view", children: [
    /* @__PURE__ */ a3("div", { class: "nas-toolbar", children: [
      /* @__PURE__ */ a3(
        "button",
        {
          type: "button",
          class: "nas-icon-btn",
          title: "\u4E0A\u4E00\u7EA7",
          disabled: !segments.length || loading,
          onClick: () => void load(listing?.parent ?? ""),
          children: "\u2190"
        }
      ),
      /* @__PURE__ */ a3("nav", { class: "nas-crumbs", "aria-label": "NAS \u8DEF\u5F84", children: crumbs.map((crumb, index) => /* @__PURE__ */ a3("span", { class: "nas-crumb-wrap", children: [
        index > 0 && /* @__PURE__ */ a3("span", { class: "nas-crumb-sep", children: "/" }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nas-crumb ${index === crumbs.length - 1 ? "is-current" : ""}`,
            onClick: () => void load(crumb.target),
            disabled: loading,
            children: crumb.label
          }
        )
      ] }, crumb.target)) }),
      /* @__PURE__ */ a3("span", { class: "nas-count", children: loading ? "\u8BFB\u53D6\u4E2D\u2026" : `${folders} \u4E2A\u6587\u4EF6\u5939 \xB7 ${files} \u4E2A\u6587\u4EF6` }),
      onUpload && /* @__PURE__ */ a3($, { children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline",
            title: `\u4E0A\u4F20\u5230 ${path || "NAS \u9ED8\u8BA4\u4F4D\u7F6E"}`,
            disabled: loading,
            onClick: () => onUpload("files"),
            children: "\u4E0A\u4F20\u6587\u4EF6"
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline",
            title: `\u628A\u6574\u4E2A\u6587\u4EF6\u5939\uFF08\u542B\u5B50\u6587\u4EF6\u5939\uFF09\u4E0A\u4F20\u5230 ${path || "NAS \u9ED8\u8BA4\u4F4D\u7F6E"}`,
            disabled: loading,
            onClick: () => onUpload("folder"),
            children: "\u4E0A\u4F20\u6587\u4EF6\u5939"
          }
        )
      ] }),
      /* @__PURE__ */ a3("button", { type: "button", class: "nas-icon-btn", title: "\u5237\u65B0", disabled: loading, onClick: () => void load(path), children: "\u21BB" })
    ] }),
    error && /* @__PURE__ */ a3("div", { class: "nas-error", children: [
      /* @__PURE__ */ a3("span", { children: error }),
      /* @__PURE__ */ a3("button", { type: "button", class: "inline-link", onClick: () => void load(path), children: "\u91CD\u8BD5" })
    ] }),
    /* @__PURE__ */ a3("div", { class: "nas-list", role: "list", children: [
      !loading && !error && entries.length === 0 && /* @__PURE__ */ a3("div", { class: "nas-empty", children: "\u8FD9\u4E2A\u6587\u4EF6\u5939\u662F\u7A7A\u7684" }),
      entries.map((entry) => {
        const hasVolCap = entry.kind === "volume" && typeof entry.capacity_total_bytes === "number" && entry.capacity_total_bytes > 0 && typeof entry.capacity_available_bytes === "number";
        const usedPct = hasVolCap ? Math.max(
          0,
          Math.min(
            100,
            Math.round(
              (entry.capacity_total_bytes - entry.capacity_available_bytes) / entry.capacity_total_bytes * 100
            )
          )
        ) : 0;
        return /* @__PURE__ */ a3(
          "div",
          {
            role: "listitem",
            class: `nas-row ${entry.kind === "file" ? "is-file" : "is-dir"}`,
            tabIndex: entry.kind === "file" ? -1 : 0,
            onClick: () => open(entry),
            onKeyDown: (e3) => {
              if (e3.key === "Enter") open(entry);
            },
            children: [
              /* @__PURE__ */ a3("span", { class: `nas-glyph kind-${entry.kind}`, "aria-hidden": "true", children: entry.kind === "volume" ? "\u25EB" : entry.kind === "dir" ? "\u25B8" : "\xB7" }),
              /* @__PURE__ */ a3("span", { class: "nas-name", title: entry.name, children: entry.name }),
              /* @__PURE__ */ a3("span", { class: "nas-size", children: entry.kind === "file" && typeof entry.size_bytes === "number" ? formatBytes(entry.size_bytes) : hasVolCap ? `\u53EF\u7528 ${formatBytes(entry.capacity_available_bytes)}` : "" }),
              /* @__PURE__ */ a3("span", { class: "nas-time", children: hasVolCap ? /* @__PURE__ */ a3("span", { class: "nas-vol-cap", title: `\u5DF2\u7528 ${usedPct}%`, children: [
                /* @__PURE__ */ a3("span", { class: "nas-vol-bar", children: /* @__PURE__ */ a3("span", { class: "nas-vol-fill", style: { width: `${usedPct}%` } }) }),
                /* @__PURE__ */ a3("span", { children: [
                  "\u5171 ",
                  formatBytes(entry.capacity_total_bytes)
                ] })
              ] }) : entry.modified_at ? new Date(entry.modified_at).toLocaleString() : "" })
            ]
          },
          entry.path
        );
      })
    ] })
  ] });
}

// src/desktop/renderer/AutoBackupModal.tsx
function formatDotTime(iso) {
  if (!iso) return "\u5C1A\u672A\u626B\u63CF";
  const d3 = new Date(iso);
  if (Number.isNaN(d3.getTime())) return iso.slice(0, 16).replace("T", " ");
  const m3 = String(d3.getMonth() + 1).padStart(2, "0");
  const day = String(d3.getDate()).padStart(2, "0");
  const hh = String(d3.getHours()).padStart(2, "0");
  const mm = String(d3.getMinutes()).padStart(2, "0");
  return `${m3}.${day} ${hh}:${mm}`;
}
function AutoBackupModal({
  rules,
  meshDevices,
  defaultTargetDevice,
  folders,
  onClose,
  onAddRule,
  onUpdateRule,
  onDeleteRule,
  onScanRule,
  onToast
}) {
  const [localDir, setLocalDir] = d2("");
  const [label, setLabel] = d2("");
  const [targetNodeId, setTargetNodeId] = d2(defaultTargetDevice.nodeId);
  const [targetFolderId, setTargetFolderId] = d2("__root__");
  const [intervalMinutes, setIntervalMinutes] = d2(30);
  const [ignoreHidden, setIgnoreHidden] = d2(true);
  const [autoEnable, setAutoEnable] = d2(false);
  const [busyAdd, setBusyAdd] = d2(false);
  const [busyRuleId, setBusyRuleId] = d2(null);
  const [dryRunMap, setDryRunMap] = d2({});
  const enabledCount = rules.filter((r3) => r3.enabled).length;
  const handlePickLocalDir = async () => {
    if (window.fognasDesktop.isBrowserPreview) {
      onToast("info", "\u6D4F\u89C8\u5668\u9884\u89C8\u6A21\u5F0F\u53EF\u76F4\u63A5\u624B\u52A8\u7C98\u8D34\u672C\u5730\u8DEF\u5F84\uFF0C\u6216\u5230 FogNAS \u684C\u9762\u7A97\u53E3\u8C03\u7528\u7CFB\u7EDF\u76EE\u5F55\u9009\u62E9\u5668");
      return;
    }
    const picked = await window.fognasDesktop.pickDirectory("\u9009\u62E9\u8981\u7EB3\u5165\u81EA\u52A8\u5907\u4EFD\u7684\u672C\u673A\u6587\u4EF6\u5939");
    if (!picked) return;
    setLocalDir(picked);
    if (!label.trim()) {
      const parts = picked.split(/[/\\]+/).filter(Boolean);
      setLabel(parts[parts.length - 1] || "");
    }
  };
  const handleCreate = async () => {
    const cleanDir = localDir.trim();
    if (!cleanDir) {
      onToast("err", "\u8BF7\u5148\u9009\u62E9\u6216\u586B\u5199\u672C\u673A\u76EE\u5F55\u8DEF\u5F84");
      return;
    }
    setBusyAdd(true);
    try {
      const ok = await onAddRule({
        localDir: cleanDir,
        label: label.trim() || void 0,
        targetNodeId,
        targetFolderId: targetFolderId === "__root__" ? null : targetFolderId,
        intervalMinutes,
        enabled: autoEnable,
        ignoreHidden
      });
      if (ok) {
        setLocalDir("");
        setLabel("");
        setAutoEnable(false);
      }
    } finally {
      setBusyAdd(false);
    }
  };
  const handleRunScan = async (rule, dryRun) => {
    setBusyRuleId(rule.id);
    try {
      const res = await onScanRule(rule.id, dryRun);
      if (res && dryRun) {
        setDryRunMap((prev) => ({ ...prev, [rule.id]: res }));
      } else if (res && !dryRun) {
        setDryRunMap((prev) => {
          const copy = { ...prev };
          delete copy[rule.id];
          return copy;
        });
      }
    } finally {
      setBusyRuleId(null);
    }
  };
  return /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
    if (e3.target === e3.currentTarget) onClose();
  }, children: /* @__PURE__ */ a3("div", { class: "home-modal dv-backup-modal", role: "dialog", "aria-modal": "true", "aria-label": "\u81EA\u52A8\u5907\u4EFD\u7BA1\u7406", children: [
    /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
      /* @__PURE__ */ a3("div", { children: [
        /* @__PURE__ */ a3("div", { style: { display: "flex", alignItems: "center", gap: "8px" }, children: [
          /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16.5px" }, children: "\u6587\u4EF6\u5939\u81EA\u52A8\u5907\u4EFD" }),
          /* @__PURE__ */ a3("span", { class: `dv-backup-status-pill ${enabledCount > 0 ? "is-on" : ""}`, children: enabledCount > 0 ? `\u81EA\u52A8\u76D1\u542C\u4E2D \xB7 ${enabledCount} \u6761\u89C4\u5219` : "\u5F53\u524D\u672A\u542F\u7528\u81EA\u52A8\u76D1\u542C\uFF08\u624B\u52A8\u6A21\u5F0F\uFF09" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "home-sub", children: "\u65B0\u6DFB\u52A0\u7684\u76EE\u5F55\u9ED8\u8BA4\u5904\u4E8E\u300C\u6682\u505C\u81EA\u52A8\u76D1\u542C\u300D\u72B6\u6001\uFF1B\u53EF\u5148\u70B9\u300C\u9884\u68C0\u5DEE\u5F02\u300D\u9884\u89C8\u589E\u91CF\uFF0C\u786E\u8BA4\u540E\u518D\u624B\u52A8\u5907\u4EFD\u6216\u6309\u9700\u5F00\u542F\u5B9A\u65F6\u540C\u6B65\u3002" })
      ] }),
      /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: onClose, children: "\u2715" })
    ] }),
    /* @__PURE__ */ a3("div", { class: "dv-backup-form-card", children: [
      /* @__PURE__ */ a3("div", { class: "dv-backup-form-title", children: "\u6DFB\u52A0\u5907\u4EFD\u76EE\u5F55\u89C4\u5219" }),
      /* @__PURE__ */ a3("div", { class: "dv-backup-dir-row", children: [
        /* @__PURE__ */ a3(
          "input",
          {
            class: "ui-input",
            placeholder: "\u8F93\u5165\u6216\u9009\u62E9\u672C\u673A\u6587\u4EF6\u5939\u8DEF\u5F84\uFF0C\u4F8B\u5982 D:\\Photos \u6216 F:\\\u540C\u6B65\\\u4F5C\u54C1\u6536\u96C6",
            value: localDir,
            onInput: (e3) => {
              const v3 = e3.target.value;
              setLocalDir(v3);
              if (!label.trim()) {
                const parts = v3.split(/[/\\]+/).filter(Boolean);
                if (parts.length > 0) setLabel(parts[parts.length - 1]);
              }
            }
          }
        ),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => void handlePickLocalDir(), children: "\u9009\u62E9\u672C\u673A\u76EE\u5F55" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-backup-form-grid", children: [
        /* @__PURE__ */ a3("label", { class: "field", children: [
          /* @__PURE__ */ a3("span", { children: "\u4E91\u76D8\u76EE\u5F55\u540D\u79F0" }),
          /* @__PURE__ */ a3(
            "input",
            {
              class: "ui-input",
              placeholder: "\u9ED8\u8BA4\u4F7F\u7528\u672C\u5730\u6587\u4EF6\u5939\u540D",
              value: label,
              onInput: (e3) => setLabel(e3.target.value)
            }
          )
        ] }),
        /* @__PURE__ */ a3("label", { class: "field", children: [
          /* @__PURE__ */ a3("span", { children: "\u5B58\u5165\u76EE\u6807\u8BBE\u5907" }),
          /* @__PURE__ */ a3(
            "select",
            {
              class: "ui-input",
              value: targetNodeId,
              onChange: (e3) => setTargetNodeId(e3.target.value),
              children: meshDevices.map((d3) => /* @__PURE__ */ a3("option", { value: d3.nodeId, children: [
                d3.name,
                d3.isDefaultTarget ? "\uFF08\u9ED8\u8BA4\uFF09" : ""
              ] }, d3.nodeId))
            }
          )
        ] }),
        /* @__PURE__ */ a3("label", { class: "field", children: [
          /* @__PURE__ */ a3("span", { children: "\u4E91\u76D8\u5F52\u5C5E\u7236\u76EE\u5F55" }),
          /* @__PURE__ */ a3(
            "select",
            {
              class: "ui-input",
              value: targetFolderId,
              onChange: (e3) => setTargetFolderId(e3.target.value),
              children: [
                /* @__PURE__ */ a3("option", { value: "__root__", children: "\u5168\u90E8\u6587\u4EF6\uFF08\u6839\u76EE\u5F55\uFF09" }),
                folders.map((f4) => /* @__PURE__ */ a3("option", { value: f4.id, children: f4.name }, f4.id))
              ]
            }
          )
        ] }),
        /* @__PURE__ */ a3("label", { class: "field", children: [
          /* @__PURE__ */ a3("span", { children: "\u5B9A\u65F6\u626B\u63CF\u5468\u671F\uFF08\u5F00\u542F\u76D1\u542C\u540E\u751F\u6548\uFF09" }),
          /* @__PURE__ */ a3(
            "select",
            {
              class: "ui-input",
              value: String(intervalMinutes),
              onChange: (e3) => setIntervalMinutes(Number(e3.target.value)),
              children: [
                /* @__PURE__ */ a3("option", { value: "15", children: "\u6BCF 15 \u5206\u949F" }),
                /* @__PURE__ */ a3("option", { value: "30", children: "\u6BCF 30 \u5206\u949F" }),
                /* @__PURE__ */ a3("option", { value: "60", children: "\u6BCF 1 \u5C0F\u65F6" }),
                /* @__PURE__ */ a3("option", { value: "360", children: "\u6BCF 6 \u5C0F\u65F6" }),
                /* @__PURE__ */ a3("option", { value: "1440", children: "\u6BCF 24 \u5C0F\u65F6" })
              ]
            }
          )
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-backup-form-foot", children: [
        /* @__PURE__ */ a3("div", { class: "dv-backup-checks", children: [
          /* @__PURE__ */ a3("label", { class: "home-check", children: [
            /* @__PURE__ */ a3(
              "input",
              {
                type: "checkbox",
                checked: ignoreHidden,
                onChange: (e3) => setIgnoreHidden(e3.target.checked)
              }
            ),
            /* @__PURE__ */ a3("span", { children: "\u5FFD\u7565\u9690\u85CF/\u4E34\u65F6\u6587\u4EF6" })
          ] }),
          /* @__PURE__ */ a3("label", { class: "home-check", title: "\u5EFA\u8BAE\u4FDD\u6301\u5173\u95ED\uFF0C\u5148\u9884\u68C0\u786E\u8BA4\u540E\u518D\u624B\u52A8\u5F00\u542F", children: [
            /* @__PURE__ */ a3(
              "input",
              {
                type: "checkbox",
                checked: autoEnable,
                onChange: (e3) => setAutoEnable(e3.target.checked)
              }
            ),
            /* @__PURE__ */ a3("span", { children: "\u6DFB\u52A0\u540E\u7ACB\u5373\u5F00\u542F\u81EA\u52A8\u76D1\u542C\uFF08\u9ED8\u8BA4\u5173\u95ED\uFF09" })
          ] })
        ] }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue",
            disabled: busyAdd || !localDir.trim(),
            onClick: () => void handleCreate(),
            children: busyAdd ? "\u6DFB\u52A0\u4E2D\u2026" : "+ \u6DFB\u52A0\u5907\u4EFD\u89C4\u5219"
          }
        )
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "dv-backup-list-wrap", children: [
      /* @__PURE__ */ a3("div", { class: "dv-backup-list-head", children: [
        /* @__PURE__ */ a3("span", { children: [
          "\u5DF2\u914D\u7F6E\u7684\u5907\u4EFD\u76EE\u5F55\uFF08",
          rules.length,
          "\uFF09"
        ] }),
        /* @__PURE__ */ a3("span", { class: "cell-sub", children: "\u589E\u91CF\u6307\u7EB9\u6BD4\u5BF9\uFF0C\u672A\u6539\u52A8\u6587\u4EF6\u4E0D\u4F1A\u91CD\u590D\u4E0A\u4F20" })
      ] }),
      rules.length === 0 ? /* @__PURE__ */ a3("div", { class: "dv-backup-empty", children: "\u6682\u65E0\u5907\u4EFD\u76EE\u5F55\u89C4\u5219\u3002\u4F60\u53EF\u4EE5\u5148\u6DFB\u52A0\u5E38\u7528\u76EE\u5F55\uFF08\u9ED8\u8BA4\u4FDD\u6301\u6682\u505C\uFF0C\u4E0D\u4F1A\u81EA\u52A8\u89E6\u53D1\u4E0A\u4F20\uFF09\uFF0C\u968F\u65F6\u6309\u9700\u300C\u9884\u68C0\u5DEE\u5F02\u300D\u6216\u300C\u7ACB\u5373\u5907\u4EFD\u300D\u3002" }) : /* @__PURE__ */ a3("div", { class: "dv-backup-rules", children: rules.map((rule) => {
        const preview = dryRunMap[rule.id];
        const isBusy = busyRuleId === rule.id;
        const parentFld = rule.targetFolderId ? folders.find((f4) => f4.id === rule.targetFolderId)?.name : null;
        return /* @__PURE__ */ a3("div", { class: `dv-backup-rule-card ${rule.enabled ? "is-enabled" : ""}`, children: [
          /* @__PURE__ */ a3("div", { class: "dv-backup-rule-top", children: [
            /* @__PURE__ */ a3("div", { style: { minWidth: 0, flex: 1 }, children: [
              /* @__PURE__ */ a3("div", { class: "dv-backup-rule-name", children: [
                /* @__PURE__ */ a3("strong", { children: rule.label }),
                /* @__PURE__ */ a3("span", { class: `dv-backup-state-chip ${rule.enabled ? "is-on" : ""}`, children: rule.enabled ? `\u81EA\u52A8\u76D1\u542C \xB7 \u6BCF ${rule.intervalMinutes} \u5206\u949F` : "\u5DF2\u6682\u505C\uFF08\u4EC5\u624B\u52A8\uFF09" })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-backup-rule-path", title: rule.localDir, children: [
                rule.localDir,
                " \u2192 ",
                rule.targetLabel,
                parentFld ? ` / ${parentFld}` : "",
                " / ",
                rule.label
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-backup-rule-meta", children: [
                "\u5DF2\u767B\u8BB0 ",
                rule.syncedFilesCount,
                " \u4E2A\u6587\u4EF6 \xB7 \u7D2F\u8BA1\u4E0A\u4F20 ",
                rule.totalBackedUpCount,
                " \u4E2A \xB7 \u4E0A\u6B21\u626B\u63CF\uFF1A",
                formatDotTime(rule.lastScanAt),
                rule.lastError && /* @__PURE__ */ a3("span", { style: { color: "var(--st-err)", marginLeft: "8px" }, children: [
                  "\u9519\u8BEF\uFF1A",
                  rule.lastError
                ] })
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "dv-backup-rule-actions", children: [
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "btn-ghost-xs",
                  disabled: isBusy,
                  title: "\u53EA\u626B\u63CF\u5BF9\u6BD4\u53D8\u66F4\uFF0C\u4E0D\u89E6\u53D1\u4E0A\u4F20",
                  onClick: () => void handleRunScan(rule, true),
                  children: isBusy ? "\u626B\u63CF\u4E2D\u2026" : "\u9884\u68C0\u5DEE\u5F02"
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "btn-primary-sm",
                  disabled: isBusy,
                  title: "\u624B\u52A8\u7ACB\u5373\u4E0A\u4F20\u65B0\u589E\u6216\u4FEE\u6539\u7684\u6587\u4EF6",
                  onClick: () => void handleRunScan(rule, false),
                  children: "\u7ACB\u5373\u5907\u4EFD"
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: `btn-ghost-xs ${rule.enabled ? "is-active-toggle" : ""}`,
                  onClick: () => void onUpdateRule(rule.id, { enabled: !rule.enabled }),
                  children: rule.enabled ? "\u6682\u505C\u81EA\u52A8" : "\u5F00\u542F\u81EA\u52A8"
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-hover-act-btn is-danger",
                  title: "\u5220\u9664\u6B64\u89C4\u5219\uFF08\u4E0D\u5220\u9664\u4EFB\u4F55\u672C\u5730\u6216\u4E91\u7AEF\u6587\u4EF6\uFF09",
                  onClick: () => void onDeleteRule(rule.id),
                  children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                }
              )
            ] })
          ] }),
          preview && /* @__PURE__ */ a3("div", { class: "dv-backup-preview-box", children: [
            /* @__PURE__ */ a3("div", { class: "dv-backup-preview-head", children: [
              /* @__PURE__ */ a3("span", { children: [
                "\u9884\u68C0\u7ED3\u679C\uFF08\u672A\u4E0A\u4F20\uFF09\uFF1A\u53D1\u73B0 ",
                /* @__PURE__ */ a3("strong", { children: preview.pendingCount }),
                " \u4E2A\u5F85\u5907\u4EFD\u6587\u4EF6\uFF08",
                formatBytes(preview.pendingBytes),
                "\uFF09\xB7 \u672A\u53D8\u66F4 ",
                preview.unchangedCount,
                " \u4E2A \xB7 \u5FFD\u7565 ",
                preview.skippedCount,
                " \u4E2A"
              ] }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "inline-link",
                  onClick: () => setDryRunMap((prev) => {
                    const c3 = { ...prev };
                    delete c3[rule.id];
                    return c3;
                  }),
                  children: "\u6536\u8D77"
                }
              )
            ] }),
            preview.sampleFiles.length > 0 && /* @__PURE__ */ a3("div", { class: "dv-backup-samples", children: [
              preview.sampleFiles.map((s3) => /* @__PURE__ */ a3("code", { class: "dv-backup-sample-tag", children: s3 }, s3)),
              preview.pendingCount > preview.sampleFiles.length && /* @__PURE__ */ a3("span", { class: "cell-sub", children: [
                "\u2026\u7B49\u5171 ",
                preview.pendingCount,
                " \u4E2A\u6587\u4EF6"
              ] })
            ] })
          ] })
        ] }, rule.id);
      }) })
    ] })
  ] }) });
}

// src/desktop/renderer/CloudAddModal.tsx
function parseRawUrls(raw) {
  const seen = /* @__PURE__ */ new Set();
  const out = [];
  for (const line of raw.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    out.push(trimmed);
  }
  return out;
}
function safeHostLabel(urlStr) {
  if (!urlStr) return "";
  try {
    return new URL(urlStr).host;
  } catch {
    return urlStr.slice(0, 42);
  }
}
function CloudAddModal({
  meshDevices,
  defaultTargetDevice,
  initialTargetNodeId,
  folders,
  initialFolderId,
  activeTransfers,
  history,
  onClose,
  onProbeUrls,
  onStartCloudAdd,
  onCancelTransfer,
  onNavigateTransfers,
  onToast
}) {
  const [rawText, setRawText] = d2("");
  const [targetNodeId, setTargetNodeId] = d2(initialTargetNodeId || defaultTargetDevice.nodeId);
  const [targetFolderId, setTargetFolderId] = d2(initialFolderId || "__root__");
  const [keepLocalCopy, setKeepLocalCopy] = d2(false);
  const [probing, setProbing] = d2(false);
  const [submitting, setSubmitting] = d2(false);
  const [probeRows, setProbeRows] = d2([]);
  const parsedUrls = w2(() => parseRawUrls(rawText), [rawText]);
  const activeCloudJobs = w2(
    () => activeTransfers.filter((t3) => Boolean(t3.sourceUrl)),
    [activeTransfers]
  );
  const recentCloudHistory = w2(
    () => history.filter((h3) => Boolean(h3.sourceUrl)).slice(0, 4),
    [history]
  );
  const selectedProbeRows = w2(
    () => probeRows.filter((row) => row.selected),
    [probeRows]
  );
  const handlePasteClipboard = async () => {
    try {
      const text = await Promise.resolve(window.fognasDesktop.readClipboard());
      const trimmed = String(text || "").trim();
      if (!trimmed) {
        onToast("info", "\u526A\u8D34\u677F\u4E2D\u6682\u65E0\u53EF\u7C98\u8D34\u7684\u94FE\u63A5\u6587\u672C");
        return;
      }
      setRawText((prev) => prev.trim() ? `${prev.trim()}
${trimmed}` : trimmed);
      setProbeRows([]);
    } catch {
      onToast("info", "\u8BF7\u76F4\u63A5\u5728\u8F93\u5165\u6846\u5185\u6309 Ctrl+V / Cmd+V \u7C98\u8D34\u94FE\u63A5");
    }
  };
  const handleProbe = async () => {
    if (parsedUrls.length === 0) {
      onToast("err", "\u8BF7\u5148\u8F93\u5165\u81F3\u5C11\u4E00\u6761 HTTP / HTTPS \u76F4\u94FE");
      return;
    }
    setProbing(true);
    try {
      const items = await onProbeUrls(parsedUrls);
      if (!items) return;
      setProbeRows(
        items.map((item) => ({
          ...item,
          selected: item.ok && !item.isHtmlWarning,
          customFileName: item.fileName
        }))
      );
      const okCount = items.filter((i3) => i3.ok).length;
      const htmlCount = items.filter((i3) => i3.isHtmlWarning).length;
      if (okCount === 0) {
        onToast("err", `\u9884\u68C0\u5B8C\u6210\uFF1A${items.length} \u6761\u94FE\u63A5\u5747\u4E0D\u53EF\u76F4\u63A5\u62C9\u53D6\uFF0C\u8BF7\u68C0\u67E5\u5730\u5740\u6216\u6743\u9650`);
      } else if (htmlCount > 0) {
        onToast("info", `\u9884\u68C0\u5B8C\u6210\uFF1A${okCount} \u6761\u53EF\u8FBE\uFF08\u5176\u4E2D ${htmlCount} \u6761\u4E3A HTML \u7F51\u9875\uFF0C\u9ED8\u8BA4\u672A\u52FE\u9009\uFF09`);
      } else {
        onToast("ok", `\u9884\u68C0\u901A\u8FC7\uFF1A\u5DF2\u8BC6\u522B ${okCount} \u4E2A\u53EF\u62C9\u53D6\u6587\u4EF6\uFF0C\u53EF\u786E\u8BA4\u6587\u4EF6\u540D\u540E\u5165\u5E93`);
      }
    } finally {
      setProbing(false);
    }
  };
  const handleSubmit = async () => {
    const itemsToSubmit = probeRows.length > 0 ? selectedProbeRows.map((row) => ({
      url: row.finalUrl || row.url,
      fileName: row.customFileName.trim() || row.fileName || void 0
    })) : parsedUrls.map((url) => ({ url }));
    if (itemsToSubmit.length === 0) {
      onToast("err", probeRows.length > 0 ? "\u8BF7\u81F3\u5C11\u52FE\u9009\u4E00\u6761\u8981\u62C9\u53D6\u7684\u94FE\u63A5" : "\u8BF7\u5148\u8F93\u5165\u81F3\u5C11\u4E00\u6761 HTTP / HTTPS \u76F4\u94FE");
      return;
    }
    setSubmitting(true);
    try {
      const res = await onStartCloudAdd({
        items: itemsToSubmit,
        targetNodeId,
        targetFolderId: targetFolderId === "__root__" ? null : targetFolderId,
        keepLocalCopy
      });
      if (res) {
        setRawText("");
        setProbeRows([]);
        onClose();
      }
    } finally {
      setSubmitting(false);
    }
  };
  const submitCount = probeRows.length > 0 ? selectedProbeRows.length : parsedUrls.length;
  return /* @__PURE__ */ a3(
    "div",
    {
      class: "modal-backdrop",
      onClick: (e3) => {
        if (e3.target === e3.currentTarget) onClose();
      },
      children: /* @__PURE__ */ a3("div", { class: "home-modal dv-cloudadd-modal", role: "dialog", "aria-modal": "true", "aria-label": "\u4E91\u6DFB\u52A0\uFF08\u79BB\u7EBF URL \u62C9\u53D6\uFF09", children: [
        /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
          /* @__PURE__ */ a3("div", { children: [
            /* @__PURE__ */ a3("div", { style: { display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }, children: [
              /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16.5px" }, children: "\u4E91\u6DFB\u52A0\uFF08\u79BB\u7EBF URL \u62C9\u53D6\uFF09" }),
              /* @__PURE__ */ a3("span", { class: "dv-backup-status-pill is-on", children: "HTTP / HTTPS \u76F4\u94FE\u62C9\u53D6 \u2192 \u591A\u8DEF\u5165\u5E93 NAS" })
            ] }),
            /* @__PURE__ */ a3("div", { class: "home-sub", children: "\u7C98\u8D34\u76F4\u94FE\u540E\u53EF\u5148\u300C\u89E3\u6790\u9884\u68C0\u300D\u786E\u8BA4\u6587\u4EF6\u540D\u4E0E\u5927\u5C0F\uFF0C\u62C9\u53D6\u5B8C\u6210\u540E\u5C06\u81EA\u52A8\u901A\u8FC7\u591A\u901A\u9053\u52A0\u901F\u5B58\u5165\u76EE\u6807\u8BBE\u5907\u5E76\u5F52\u5165\u6307\u5B9A\u76EE\u5F55\u3002" })
          ] }),
          /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: onClose, children: "\u2715" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dv-backup-form-card", children: [
          /* @__PURE__ */ a3("div", { class: "dv-cloudadd-input-head", children: [
            /* @__PURE__ */ a3("span", { class: "dv-backup-form-title", children: "\u4E0B\u8F7D\u94FE\u63A5\uFF08\u652F\u6301\u6BCF\u884C\u4E00\u6761\uFF0C\u6700\u591A 20 \u6761\uFF09" }),
            /* @__PURE__ */ a3("div", { class: "dv-cloudadd-input-tools", children: [
              /* @__PURE__ */ a3("button", { type: "button", class: "btn-ghost-xs", onClick: () => void handlePasteClipboard(), children: "\u7C98\u8D34\u526A\u8D34\u677F" }),
              rawText.trim() && /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "btn-ghost-xs",
                  onClick: () => {
                    setRawText("");
                    setProbeRows([]);
                  },
                  children: "\u6E05\u7A7A"
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "btn-ghost-xs",
                  disabled: probing || parsedUrls.length === 0,
                  onClick: () => void handleProbe(),
                  children: probing ? "\u89E3\u6790\u4E2D\u2026" : `\u89E3\u6790\u9884\u68C0${parsedUrls.length > 0 ? ` (${parsedUrls.length})` : ""}`
                }
              )
            ] })
          ] }),
          /* @__PURE__ */ a3(
            "textarea",
            {
              class: "ui-input dv-cloudadd-textarea",
              rows: 4,
              placeholder: "https://example.com/archive/dataset.zip\nhttps://cdn.example.org/videos/demo.mp4",
              value: rawText,
              onInput: (e3) => {
                setRawText(e3.target.value);
                if (probeRows.length > 0) setProbeRows([]);
              }
            }
          ),
          /* @__PURE__ */ a3("div", { class: "dv-backup-form-grid", children: [
            /* @__PURE__ */ a3("div", { class: "form-field", children: [
              /* @__PURE__ */ a3("label", { children: "\u5B58\u5165\u76EE\u6807\u8BBE\u5907" }),
              /* @__PURE__ */ a3(
                "select",
                {
                  class: "ui-input",
                  value: targetNodeId,
                  onChange: (e3) => setTargetNodeId(e3.target.value),
                  children: meshDevices.map((d3) => /* @__PURE__ */ a3("option", { value: d3.nodeId, children: [
                    d3.name,
                    d3.isDefaultTarget ? "\uFF08\u9ED8\u8BA4\uFF09" : ""
                  ] }, d3.nodeId))
                }
              )
            ] }),
            /* @__PURE__ */ a3("div", { class: "form-field", children: [
              /* @__PURE__ */ a3("label", { children: "\u5F52\u5165\u4E91\u76D8\u6587\u4EF6\u5939" }),
              /* @__PURE__ */ a3(
                "select",
                {
                  class: "ui-input",
                  value: targetFolderId,
                  onChange: (e3) => setTargetFolderId(e3.target.value),
                  children: [
                    /* @__PURE__ */ a3("option", { value: "__root__", children: "\u5168\u90E8\u6587\u4EF6\u6839\u76EE\u5F55" }),
                    folders.map((f4) => /* @__PURE__ */ a3("option", { value: f4.id, children: f4.name }, f4.id))
                  ]
                }
              )
            ] })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-backup-form-foot", children: [
            /* @__PURE__ */ a3("label", { class: "toggle-line", style: { fontSize: "12.5px" }, children: [
              /* @__PURE__ */ a3(
                "input",
                {
                  type: "checkbox",
                  checked: keepLocalCopy,
                  onChange: (e3) => setKeepLocalCopy(e3.target.checked)
                }
              ),
              /* @__PURE__ */ a3("span", { children: "\u540C\u65F6\u5728\u300C\u672C\u673A\u4E0B\u8F7D\u76EE\u5F55\u300D\u4FDD\u7559\u4E00\u4EFD\u526F\u672C\uFF08\u9ED8\u8BA4\u5173\u95ED\uFF0C\u5165\u5E93\u540E\u81EA\u52A8\u6E05\u7406\u4E34\u65F6\u7F13\u5B58\uFF09" })
            ] }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "dv-btn-blue",
                disabled: submitting || submitCount === 0,
                onClick: () => void handleSubmit(),
                children: submitting ? "\u6B63\u5728\u63D0\u4EA4\u2026" : submitCount > 0 ? `\u5F00\u59CB\u62C9\u53D6\u5E76\u5B58\u5165 NAS (${submitCount})` : "\u5F00\u59CB\u62C9\u53D6\u5E76\u5B58\u5165 NAS"
              }
            )
          ] })
        ] }),
        probeRows.length > 0 && /* @__PURE__ */ a3("div", { class: "dv-backup-list-wrap", children: [
          /* @__PURE__ */ a3("div", { class: "dv-backup-list-head", children: [
            /* @__PURE__ */ a3("span", { children: [
              "\u94FE\u63A5\u9884\u68C0\u7ED3\u679C\uFF08\u5DF2\u9009 ",
              selectedProbeRows.length,
              " / ",
              probeRows.length,
              "\uFF09"
            ] }),
            /* @__PURE__ */ a3("span", { class: "cell-sub", children: "\u4EC5\u63A2\u6D4B\u54CD\u5E94\u5934\uFF0C\u5C1A\u672A\u4E0B\u8F7D\u6B63\u6587" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-list", children: probeRows.map((row, idx) => /* @__PURE__ */ a3(
            "div",
            {
              class: `dv-cloudadd-probe-row ${!row.ok ? "is-err" : row.isHtmlWarning ? "is-warn" : "is-ok"}`,
              children: [
                /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", style: { opacity: 1 }, children: /* @__PURE__ */ a3(
                  "input",
                  {
                    type: "checkbox",
                    checked: row.selected,
                    disabled: !row.ok,
                    onChange: (e3) => {
                      const checked = e3.target.checked;
                      setProbeRows(
                        (prev) => prev.map((item, i3) => i3 === idx ? { ...item, selected: checked } : item)
                      );
                    }
                  }
                ) }),
                /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-main", children: [
                  /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-top", children: [
                    /* @__PURE__ */ a3(
                      "input",
                      {
                        class: "ui-input dv-cloudadd-name-input",
                        value: row.customFileName,
                        disabled: !row.ok,
                        "aria-label": "\u4FDD\u5B58\u6587\u4EF6\u540D",
                        placeholder: "\u4FDD\u5B58\u6587\u4EF6\u540D",
                        onInput: (e3) => {
                          const val = e3.target.value;
                          setProbeRows(
                            (prev) => prev.map((item, i3) => i3 === idx ? { ...item, customFileName: val } : item)
                          );
                        }
                      }
                    ),
                    /* @__PURE__ */ a3(
                      "span",
                      {
                        class: `dv-cloudadd-badge ${!row.ok ? "is-err" : row.isHtmlWarning ? "is-warn" : "is-ok"}`,
                        children: !row.ok ? row.statusCode ? `HTTP ${row.statusCode}` : "\u4E0D\u53EF\u8FBE" : row.isHtmlWarning ? "\u7591\u4F3C\u7F51\u9875 HTML" : "\u53EF\u76F4\u94FE\u62C9\u53D6"
                      }
                    )
                  ] }),
                  /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-meta", children: [
                    /* @__PURE__ */ a3("span", { children: row.sizeBytes !== null ? formatBytes(row.sizeBytes) : "\u5927\u5C0F\u672A\u77E5\uFF08\u6D41\u5F0F\uFF09" }),
                    row.contentType && /* @__PURE__ */ a3("span", { children: [
                      "\xB7 ",
                      row.contentType.split(";")[0]
                    ] }),
                    row.supportsRange && /* @__PURE__ */ a3("span", { children: "\xB7 \u652F\u6301\u65AD\u70B9\u8303\u56F4" }),
                    /* @__PURE__ */ a3("span", { class: "dv-cloudadd-url-mini", title: row.finalUrl || row.url, children: [
                      "\xB7 ",
                      safeHostLabel(row.finalUrl || row.url)
                    ] })
                  ] }),
                  row.error && /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-err", children: row.error }),
                  row.ok && row.isHtmlWarning && /* @__PURE__ */ a3("div", { class: "dv-cloudadd-probe-warn", children: "\u8BE5\u94FE\u63A5\u8FD4\u56DE\u7684\u662F\u7F51\u9875\uFF08text/html\uFF09\uFF0C\u53EF\u80FD\u662F\u767B\u5F55\u9875\u6216\u8DF3\u8F6C\u9875\uFF1B\u5982\u786E\u8BA4\u8981\u4FDD\u5B58\u8BF7\u624B\u52A8\u52FE\u9009\u3002" })
                ] }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "btn-ghost-xs",
                    title: "\u79FB\u9664\u8BE5\u6761\u76EE",
                    onClick: () => setProbeRows((prev) => prev.filter((_3, i3) => i3 !== idx)),
                    children: "\u2715"
                  }
                )
              ]
            },
            `${row.url}_${idx}`
          )) })
        ] }),
        (activeCloudJobs.length > 0 || recentCloudHistory.length > 0) && /* @__PURE__ */ a3("div", { class: "dv-backup-list-wrap", children: [
          /* @__PURE__ */ a3("div", { class: "dv-backup-list-head", children: [
            /* @__PURE__ */ a3("span", { children: "\u6700\u8FD1\u4E91\u6DFB\u52A0\u4EFB\u52A1" }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "inline-link",
                onClick: () => {
                  onClose();
                  onNavigateTransfers();
                },
                children: "\u524D\u5F80\u4F20\u8F93\u961F\u5217 \u2192"
              }
            )
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-list", children: [
            activeCloudJobs.map((job) => /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-row", children: [
              /* @__PURE__ */ a3("div", { style: { minWidth: 0, flex: 1 }, children: [
                /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-name", children: [
                  /* @__PURE__ */ a3("span", { class: "live-tag", style: { marginRight: "6px" }, children: job.status === "fetching_url" ? "\u62C9\u53D6\u76F4\u94FE\u4E2D" : job.status === "queued" ? "\u6392\u961F\u4E2D" : "\u5B58\u5165 NAS \u4E2D" }),
                  job.fileName
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-meta", children: [
                  job.speedMbps.toFixed(1),
                  " Mbps \xB7 ",
                  job.progressPct.toFixed(1),
                  "% \xB7 \u5269\u4F59 ",
                  formatEta(job.etaSeconds),
                  " \xB7",
                  " ",
                  safeHostLabel(job.sourceUrl)
                ] })
              ] }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "btn-danger-ghost",
                  onClick: () => onCancelTransfer(job.planId),
                  children: "\u4E2D\u6B62"
                }
              )
            ] }, job.planId)),
            recentCloudHistory.map((item) => /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-row", children: [
              /* @__PURE__ */ a3("div", { style: { minWidth: 0, flex: 1 }, children: [
                /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-name", children: item.fileName }),
                /* @__PURE__ */ a3("div", { class: "dv-cloudadd-recent-meta", children: [
                  item.sizeBytes > 0 ? `${formatBytes(item.sizeBytes)} \xB7 ` : "",
                  safeHostLabel(item.sourceUrl),
                  item.targetLabel ? ` \u2192 ${item.targetLabel}` : "",
                  item.errorMessage ? ` \xB7 ${item.errorMessage}` : ""
                ] })
              ] }),
              /* @__PURE__ */ a3(
                "span",
                {
                  class: `mini-badge tone-${item.status === "completed" ? "ok" : item.status === "cancelled" ? "idle" : "err"}`,
                  children: item.status === "completed" ? "\u5DF2\u5165\u5E93" : item.status === "cancelled" ? "\u5DF2\u4E2D\u6B62" : "\u5931\u8D25"
                }
              )
            ] }, item.planId))
          ] })
        ] })
      ] })
    }
  );
}

// src/desktop/renderer/DriveSpecialViews.tsx
function formatDotDate(iso) {
  if (!iso) return "--";
  const d3 = new Date(iso);
  if (Number.isNaN(d3.getTime())) {
    return iso.slice(0, 16).replace("T", " ").replace(/-/g, ".");
  }
  const y3 = d3.getFullYear();
  const m3 = String(d3.getMonth() + 1).padStart(2, "0");
  const day = String(d3.getDate()).padStart(2, "0");
  const hh = String(d3.getHours()).padStart(2, "0");
  const mm = String(d3.getMinutes()).padStart(2, "0");
  return `${y3}.${m3}.${day} ${hh}:${mm}`;
}
function formatSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "--";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${value} B` : `${value.toFixed(2)} ${units[idx]}`;
}
function getFileKey(file) {
  return file.contentHash || file.fileName;
}
function RecycleBinView({
  files,
  trashedMap,
  purgedCount,
  folderById,
  getDisplayName,
  onRestore,
  onPurge,
  onRestoreAllPurged
}) {
  const [selected, setSelected] = d2(/* @__PURE__ */ new Set());
  const [confirmEmptyOpen, setConfirmEmptyOpen] = d2(false);
  const allKeys = files.map(getFileKey);
  const allChecked = allKeys.length > 0 && allKeys.every((k2) => selected.has(k2));
  const toggleAll = () => {
    if (allChecked) setSelected(/* @__PURE__ */ new Set());
    else setSelected(new Set(allKeys));
  };
  const toggleOne = (key) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };
  const selectedKeys = allKeys.filter((k2) => selected.has(k2));
  return /* @__PURE__ */ a3("div", { class: "dv-special-stage", children: [
    /* @__PURE__ */ a3("div", { class: "dv-special-banner", children: [
      /* @__PURE__ */ a3("div", { class: "dv-special-banner-left", children: [
        /* @__PURE__ */ a3("span", { class: "dv-special-badge is-trash", children: [
          /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
          "\u56DE\u6536\u7AD9"
        ] }),
        /* @__PURE__ */ a3("span", { class: "dv-special-desc", children: "\u79FB\u5165\u56DE\u6536\u7AD9\u7684\u6587\u4EF6\u5DF2\u4ECE\u4E91\u76D8\u4E3B\u5217\u8868\u4E0E\u641C\u7D22\u4E2D\u9690\u85CF\uFF0C\u53EF\u968F\u65F6\u8FD8\u539F\u5230\u539F\u76EE\u5F55\uFF1B\u5F7B\u5E95\u6E05\u9664\u4EC5\u4ECE\u4E91\u76D8\u7D22\u5F15\u9690\u85CF\uFF0C\u4E0D\u5F71\u54CD\u7FA4\u6656 NAS \u7269\u7406\u5907\u4EFD\u3002" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-special-actions", children: selectedKeys.length > 0 ? /* @__PURE__ */ a3($, { children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue",
            onClick: () => {
              onRestore(selectedKeys);
              setSelected(/* @__PURE__ */ new Set());
            },
            children: [
              "\u8FD8\u539F\u9009\u4E2D (",
              selectedKeys.length,
              ")"
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline is-danger",
            onClick: () => {
              onPurge(selectedKeys);
              setSelected(/* @__PURE__ */ new Set());
            },
            children: [
              "\u5F7B\u5E95\u6E05\u9664 (",
              selectedKeys.length,
              ")"
            ]
          }
        ),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setSelected(/* @__PURE__ */ new Set()), children: "\u53D6\u6D88\u9009\u62E9" })
      ] }) : /* @__PURE__ */ a3($, { children: files.length > 0 && /* @__PURE__ */ a3($, { children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline",
            onClick: () => {
              onRestore(allKeys);
              setSelected(/* @__PURE__ */ new Set());
            },
            children: "\u5168\u90E8\u8FD8\u539F"
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline is-danger",
            onClick: () => setConfirmEmptyOpen(true),
            children: "\u6E05\u7A7A\u56DE\u6536\u7AD9"
          }
        )
      ] }) }) })
    ] }),
    files.length === 0 ? /* @__PURE__ */ a3("div", { class: "dv-empty-state", children: [
      /* @__PURE__ */ a3("div", { class: "dv-special-emblem", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "28", height: "28", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) }),
      /* @__PURE__ */ a3("div", { class: "dv-empty-title", children: "\u56DE\u6536\u7AD9\u4E3A\u7A7A" }),
      /* @__PURE__ */ a3("div", { class: "dv-empty-sub", children: "\u5728\u4E91\u76D8\u5217\u8868\u4E2D\u53F3\u952E\u6587\u4EF6\u6216\u6309 Delete \u952E\u5373\u53EF\u5C06\u4E0D\u9700\u8981\u5C55\u793A\u7684\u6587\u4EF6\u79FB\u5165\u6B64\u5904" }),
      purgedCount > 0 && /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", style: { marginTop: "6px" }, onClick: onRestoreAllPurged, children: [
        "\u6062\u590D\u5DF2\u5F7B\u5E95\u9690\u85CF\u7684 ",
        purgedCount,
        " \u9879\u8BB0\u5F55"
      ] })
    ] }) : /* @__PURE__ */ a3("div", { class: "dv-list-wrap", children: [
      /* @__PURE__ */ a3("div", { class: "dv-table-head", children: [
        /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
          /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", children: /* @__PURE__ */ a3("input", { type: "checkbox", checked: allChecked, onChange: toggleAll, "aria-label": "\u5168\u9009\u56DE\u6536\u7AD9" }) }),
          /* @__PURE__ */ a3("span", { children: "\u6587\u4EF6\u540D" }),
          /* @__PURE__ */ a3("span", { class: "dv-loaded-count", children: [
            "\u5171 ",
            files.length,
            " \u9879"
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dv-col-size", children: "\u5927\u5C0F" }),
        /* @__PURE__ */ a3("div", { class: "dv-col-type", children: "\u539F\u76EE\u5F55" }),
        /* @__PURE__ */ a3("div", { class: "dv-col-time", children: "\u79FB\u5165\u65F6\u95F4" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-table-body", children: files.map((file) => {
        const key = getFileKey(file);
        const meta = trashedMap[key];
        const originFolder = meta?.previousFolderId ? folderById.get(meta.previousFolderId)?.name : null;
        const checked = selected.has(key);
        const displayName = getDisplayName(file);
        return /* @__PURE__ */ a3(
          "div",
          {
            class: `dv-row ${checked ? "is-selected" : ""}`,
            onClick: () => toggleOne(key),
            children: [
              /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
                /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3("input", { type: "checkbox", checked, onChange: () => toggleOne(key), "aria-label": `\u9009\u62E9 ${displayName}` }) }),
                /* @__PURE__ */ a3("span", { class: "dv-row-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(file.fileName), size: 32 }) }),
                /* @__PURE__ */ a3("span", { class: "dv-row-name-text", title: displayName, children: displayName }),
                /* @__PURE__ */ a3("div", { class: "dv-row-hover-actions", onClick: (e3) => e3.stopPropagation(), children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "btn-ghost-xs",
                      onClick: () => onRestore([key]),
                      children: "\u8FD8\u539F"
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-hover-act-btn is-danger",
                      title: "\u4ECE\u76EE\u5F55\u5F7B\u5E95\u6E05\u9664",
                      onClick: () => onPurge([key]),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M18 6L6 18M6 6l12 12", "stroke-linecap": "round" }) })
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-col-size dv-muted-cell", children: formatSize(file.sizeBytes) }),
              /* @__PURE__ */ a3("div", { class: "dv-col-type dv-muted-cell", children: originFolder || "\u5168\u90E8\u6587\u4EF6" }),
              /* @__PURE__ */ a3("div", { class: "dv-col-time dv-muted-cell", children: formatDotDate(meta?.trashedAt || file.updatedAt) })
            ]
          },
          key
        );
      }) }),
      purgedCount > 0 && /* @__PURE__ */ a3("div", { class: "dv-purged-foot", children: [
        /* @__PURE__ */ a3("span", { children: [
          "\u53E6\u6709 ",
          purgedCount,
          " \u9879\u5DF2\u5F7B\u5E95\u6E05\u9664\u9690\u85CF\uFF08\u672A\u5F71\u54CD NAS \u7269\u7406\u5907\u4EFD\uFF09"
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "inline-link", onClick: onRestoreAllPurged, children: "\u6062\u590D\u5DF2\u9690\u85CF\u8BB0\u5F55" })
      ] })
    ] }),
    confirmEmptyOpen && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
      if (e3.target === e3.currentTarget) setConfirmEmptyOpen(false);
    }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "420px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u786E\u8BA4\u6E05\u7A7A\u56DE\u6536\u7AD9", children: [
      /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u6E05\u7A7A\u56DE\u6536\u7AD9" }),
          /* @__PURE__ */ a3("div", { class: "home-sub", children: [
            "\u5C06\u4ECE\u4E91\u76D8\u5217\u8868\u5F7B\u5E95\u6E05\u9664\u5F53\u524D ",
            files.length,
            " \u4E2A\u9879\u76EE\uFF08\u7FA4\u6656 NAS \u7269\u7406\u5907\u4EFD\u4E0D\u4F1A\u88AB\u5220\u9664\uFF09\u3002"
          ] })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setConfirmEmptyOpen(false), children: "\u2715" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "form-actions", children: [
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setConfirmEmptyOpen(false), children: "\u53D6\u6D88" }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue is-danger-solid",
            onClick: () => {
              onPurge(allKeys);
              setSelected(/* @__PURE__ */ new Set());
              setConfirmEmptyOpen(false);
            },
            children: "\u786E\u8BA4\u6E05\u7A7A"
          }
        )
      ] })
    ] }) })
  ] });
}
function PrivateVaultView({
  files,
  hasPasscode,
  unlocked,
  dispatchingHash,
  getDisplayName,
  onSetupPasscode,
  onVerifyPasscode,
  onUnlockSuccess,
  onLockNow,
  onOpenFileDetail,
  onDownloadFile,
  onSendFile,
  onRemoveFromVault,
  onMoveToTrash
}) {
  const [passInput, setPassInput] = d2("");
  const [confirmInput, setConfirmInput] = d2("");
  const [formErr, setFormErr] = d2("");
  const [submitting, setSubmitting] = d2(false);
  const [changeModalOpen, setChangeModalOpen] = d2(false);
  const [curPass, setCurPass] = d2("");
  const [newPass, setNewPass] = d2("");
  const [newPassConfirm, setNewPassConfirm] = d2("");
  const [selected, setSelected] = d2(/* @__PURE__ */ new Set());
  const handleInitialSetup = async () => {
    setFormErr("");
    if (passInput.trim().length < 4) {
      setFormErr("\u53E3\u4EE4\u81F3\u5C11\u9700\u8981 4 \u4F4D\u5B57\u7B26");
      return;
    }
    if (passInput !== confirmInput) {
      setFormErr("\u4E24\u6B21\u8F93\u5165\u7684\u53E3\u4EE4\u4E0D\u4E00\u81F4");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onSetupPasscode(passInput.trim());
      if (ok) {
        setPassInput("");
        setConfirmInput("");
        onUnlockSuccess();
      }
    } finally {
      setSubmitting(false);
    }
  };
  const handleUnlock = async () => {
    setFormErr("");
    if (!passInput.trim()) {
      setFormErr("\u8BF7\u8F93\u5165\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onVerifyPasscode(passInput.trim());
      if (ok) {
        setPassInput("");
        onUnlockSuccess();
      } else {
        setFormErr("\u53E3\u4EE4\u9A8C\u8BC1\u672A\u901A\u8FC7\uFF0C\u8BF7\u91CD\u8BD5");
      }
    } finally {
      setSubmitting(false);
    }
  };
  const handleChangePasscode = async () => {
    setFormErr("");
    if (newPass.trim().length < 4) {
      setFormErr("\u65B0\u53E3\u4EE4\u81F3\u5C11 4 \u4F4D");
      return;
    }
    if (newPass !== newPassConfirm) {
      setFormErr("\u4E24\u6B21\u8F93\u5165\u7684\u65B0\u53E3\u4EE4\u4E0D\u4E00\u81F4");
      return;
    }
    setSubmitting(true);
    try {
      const ok = await onSetupPasscode(newPass.trim(), curPass.trim());
      if (ok) {
        setCurPass("");
        setNewPass("");
        setNewPassConfirm("");
        setChangeModalOpen(false);
      }
    } finally {
      setSubmitting(false);
    }
  };
  if (!hasPasscode) {
    return /* @__PURE__ */ a3("div", { class: "dv-vault-gate", children: /* @__PURE__ */ a3("div", { class: "dv-vault-card", children: [
      /* @__PURE__ */ a3("div", { class: "dv-vault-shield", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "28", height: "28", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
        /* @__PURE__ */ a3("path", { d: "M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z", "stroke-linejoin": "round" }),
        /* @__PURE__ */ a3("rect", { x: "9", y: "11", width: "6", height: "5", rx: "1.2" }),
        /* @__PURE__ */ a3("path", { d: "M10.2 11V9.5a1.8 1.8 0 0 1 3.6 0V11" })
      ] }) }),
      /* @__PURE__ */ a3("h2", { class: "dv-vault-title", children: "\u5F00\u542F FogNAS \u9690\u85CF\u7A7A\u95F4" }),
      /* @__PURE__ */ a3("p", { class: "dv-vault-desc", children: [
        "\u79FB\u5165\u9690\u85CF\u7A7A\u95F4\u7684\u79C1\u5BC6\u6587\u4EF6\u5C06\u4ECE\u4E91\u76D8\u4E3B\u76EE\u5F55\u3001\u6700\u8FD1\u6587\u4EF6\u3001\u5168\u5C40\u641C\u7D22\u548C\u9996\u9875\u5FEB\u7167\u4E2D\u5B8C\u5168\u9690\u8EAB\uFF1B\u72EC\u7ACB\u53E3\u4EE4\u91C7\u7528\u672C\u5730 ",
        /* @__PURE__ */ a3("code", { children: "scrypt" }),
        " \u52A0\u76D0\u54C8\u5E0C\u4FDD\u62A4\u3002"
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-vault-form", children: [
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u8BBE\u7F6E\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4\uFF084~32 \u4F4D\uFF09",
            value: passInput,
            onInput: (e3) => setPassInput(e3.target.value)
          }
        ),
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u518D\u6B21\u786E\u8BA4\u53E3\u4EE4",
            value: confirmInput,
            onInput: (e3) => setConfirmInput(e3.target.value),
            onKeyDown: (e3) => {
              if (e3.key === "Enter") void handleInitialSetup();
            }
          }
        ),
        formErr && /* @__PURE__ */ a3("div", { class: "dv-vault-err", children: formErr }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue",
            style: { justifyContent: "center", width: "100%", height: "38px" },
            disabled: submitting,
            onClick: () => void handleInitialSetup(),
            children: submitting ? "\u6B63\u5728\u5B89\u5168\u5F00\u542F\u2026" : "\u8BBE\u7F6E\u53E3\u4EE4\u5E76\u5F00\u542F\u9690\u85CF\u7A7A\u95F4"
          }
        )
      ] })
    ] }) });
  }
  if (!unlocked) {
    return /* @__PURE__ */ a3("div", { class: "dv-vault-gate", children: /* @__PURE__ */ a3("div", { class: "dv-vault-card", children: [
      /* @__PURE__ */ a3("div", { class: "dv-vault-shield is-locked", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "28", height: "28", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
        /* @__PURE__ */ a3("rect", { x: "5", y: "11", width: "14", height: "10", rx: "2.5" }),
        /* @__PURE__ */ a3("path", { d: "M8 11V7.5a4 4 0 0 1 8 0V11", "stroke-linecap": "round" }),
        /* @__PURE__ */ a3("circle", { cx: "12", cy: "16", r: "1.3", fill: "currentColor" })
      ] }) }),
      /* @__PURE__ */ a3("h2", { class: "dv-vault-title", children: "\u9690\u85CF\u7A7A\u95F4\u5DF2\u9501\u5B9A" }),
      /* @__PURE__ */ a3("p", { class: "dv-vault-desc", children: files.length > 0 ? `\u5F53\u524D\u4FDD\u62A4\u7740 ${files.length} \u4E2A\u79C1\u5BC6\u6587\u4EF6\uFF0C\u8BF7\u8F93\u5165\u72EC\u7ACB\u53E3\u4EE4\u89E3\u9501\u67E5\u770B\u3002` : "\u8BF7\u8F93\u5165\u9690\u85CF\u7A7A\u95F4\u72EC\u7ACB\u53E3\u4EE4\u4EE5\u8FDB\u5165\u7BA1\u7406\u3002" }),
      /* @__PURE__ */ a3("div", { class: "dv-vault-form", children: [
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u8F93\u5165\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4\u2026",
            value: passInput,
            autoFocus: true,
            onInput: (e3) => setPassInput(e3.target.value),
            onKeyDown: (e3) => {
              if (e3.key === "Enter") void handleUnlock();
            }
          }
        ),
        formErr && /* @__PURE__ */ a3("div", { class: "dv-vault-err", children: formErr }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue",
            style: { justifyContent: "center", width: "100%", height: "38px" },
            disabled: submitting,
            onClick: () => void handleUnlock(),
            children: submitting ? "\u6821\u9A8C\u53E3\u4EE4\u4E2D\u2026" : "\u89E3\u9501\u9690\u85CF\u7A7A\u95F4"
          }
        )
      ] })
    ] }) });
  }
  const allKeys = files.map(getFileKey);
  const allChecked = allKeys.length > 0 && allKeys.every((k2) => selected.has(k2));
  const selectedKeys = allKeys.filter((k2) => selected.has(k2));
  return /* @__PURE__ */ a3("div", { class: "dv-special-stage", children: [
    /* @__PURE__ */ a3("div", { class: "dv-special-banner is-vault-open", children: [
      /* @__PURE__ */ a3("div", { class: "dv-special-banner-left", children: [
        /* @__PURE__ */ a3("span", { class: "dv-special-badge is-vault", children: [
          /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: [
            /* @__PURE__ */ a3("rect", { x: "5", y: "11", width: "14", height: "10", rx: "2" }),
            /* @__PURE__ */ a3("path", { d: "M8 11V7a4 4 0 0 1 7.6-1.6", "stroke-linecap": "round" })
          ] }),
          "\u9690\u85CF\u7A7A\u95F4\u5DF2\u89E3\u9501"
        ] }),
        /* @__PURE__ */ a3("span", { class: "dv-special-desc", children: "\u6B64\u5904\u6587\u4EF6\u5728\u5E38\u89C4\u76EE\u5F55\u4E0E\u5168\u5C40\u641C\u7D22\u4E2D\u5747\u4E0D\u53EF\u89C1\uFF1B\u79BB\u5F00\u524D\u53EF\u70B9\u51FB\u53F3\u4FA7\u300C\u7ACB\u5373\u9501\u5B9A\u300D\u3002" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-special-actions", children: [
        selectedKeys.length > 0 && /* @__PURE__ */ a3($, { children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => {
                onRemoveFromVault(selectedKeys);
                setSelected(/* @__PURE__ */ new Set());
              },
              children: [
                "\u79FB\u51FA\u9690\u85CF\u7A7A\u95F4 (",
                selectedKeys.length,
                ")"
              ]
            }
          ),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline is-danger",
              onClick: () => {
                onMoveToTrash(selectedKeys);
                setSelected(/* @__PURE__ */ new Set());
              },
              children: [
                "\u79FB\u5165\u56DE\u6536\u7AD9 (",
                selectedKeys.length,
                ")"
              ]
            }
          )
        ] }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-pill-outline",
            onClick: () => {
              setFormErr("");
              setCurPass("");
              setNewPass("");
              setNewPassConfirm("");
              setChangeModalOpen(true);
            },
            children: "\u4FEE\u6539\u53E3\u4EE4"
          }
        ),
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: onLockNow, children: "\u7ACB\u5373\u9501\u5B9A" })
      ] })
    ] }),
    files.length === 0 ? /* @__PURE__ */ a3("div", { class: "dv-empty-state", children: [
      /* @__PURE__ */ a3("div", { class: "dv-special-emblem", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "28", height: "28", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M12 3l7 3v6c0 4.5-3 7.8-7 9-4-1.2-7-4.5-7-9V6l7-3z", "stroke-linejoin": "round" }) }) }),
      /* @__PURE__ */ a3("div", { class: "dv-empty-title", children: "\u9690\u85CF\u7A7A\u95F4\u6682\u65E0\u6587\u4EF6" }),
      /* @__PURE__ */ a3("div", { class: "dv-empty-sub", children: "\u5728\u4E91\u76D8\u5217\u8868\u4E2D\u53F3\u952E\u4EFB\u610F\u6587\u4EF6\u9009\u62E9\u300C\u79FB\u5165\u9690\u85CF\u7A7A\u95F4\u300D\uFF0C\u5373\u53EF\u5C06\u5176\u5B89\u5168\u9690\u85CF\u5230\u6B64\u5904" })
    ] }) : /* @__PURE__ */ a3("div", { class: "dv-list-wrap", children: [
      /* @__PURE__ */ a3("div", { class: "dv-table-head", children: [
        /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
          /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", children: /* @__PURE__ */ a3(
            "input",
            {
              type: "checkbox",
              checked: allChecked,
              onChange: () => setSelected(allChecked ? /* @__PURE__ */ new Set() : new Set(allKeys)),
              "aria-label": "\u5168\u9009\u9690\u85CF\u6587\u4EF6"
            }
          ) }),
          /* @__PURE__ */ a3("span", { children: "\u6587\u4EF6\u540D" }),
          /* @__PURE__ */ a3("span", { class: "dv-loaded-count", children: [
            "\u5171 ",
            files.length,
            " \u4E2A\u79C1\u5BC6\u6587\u4EF6"
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dv-col-size", children: "\u5927\u5C0F" }),
        /* @__PURE__ */ a3("div", { class: "dv-col-type", children: "\u7C7B\u578B" }),
        /* @__PURE__ */ a3("div", { class: "dv-col-time", children: "\u4FEE\u6539\u65F6\u95F4" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-table-body", children: files.map((file) => {
        const key = getFileKey(file);
        const displayName = getDisplayName(file);
        const checked = selected.has(key);
        return /* @__PURE__ */ a3(
          "div",
          {
            class: `dv-row ${checked ? "is-selected" : ""}`,
            onClick: () => onOpenFileDetail(key),
            children: [
              /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
                /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3(
                  "input",
                  {
                    type: "checkbox",
                    checked,
                    onChange: () => setSelected((prev) => {
                      const next = new Set(prev);
                      if (next.has(key)) next.delete(key);
                      else next.add(key);
                      return next;
                    }),
                    "aria-label": `\u9009\u62E9 ${displayName}`
                  }
                ) }),
                /* @__PURE__ */ a3("span", { class: "dv-row-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(file.fileName), size: 32 }) }),
                /* @__PURE__ */ a3("span", { class: "dv-row-name-text", title: displayName, children: displayName }),
                /* @__PURE__ */ a3("div", { class: "dv-row-hover-actions", onClick: (e3) => e3.stopPropagation(), children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "btn-ghost-xs",
                      onClick: () => onRemoveFromVault([key]),
                      children: "\u79FB\u51FA"
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-hover-act-btn",
                      title: "\u4E92\u4F20\u7ED9\u4E92\u8054\u8BBE\u5907",
                      disabled: file.available === false,
                      onClick: () => onSendFile(file),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                        /* @__PURE__ */ a3("circle", { cx: "18", cy: "5", r: "2.7" }),
                        /* @__PURE__ */ a3("circle", { cx: "6", cy: "12", r: "2.7" }),
                        /* @__PURE__ */ a3("circle", { cx: "18", cy: "19", r: "2.7" }),
                        /* @__PURE__ */ a3("path", { d: "M8.5 13.4l7 4.2M15.5 6.4l-7 4.2" })
                      ] })
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-hover-act-btn",
                      title: "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A",
                      disabled: dispatchingHash === file.contentHash || file.available === false,
                      onClick: () => onDownloadFile(file),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M12 4v11m0 0l-4-4m4 4l4-4M5 19h14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-hover-act-btn is-danger",
                      title: "\u79FB\u5165\u56DE\u6536\u7AD9",
                      onClick: () => onMoveToTrash([key]),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-col-size dv-muted-cell", children: formatSize(file.sizeBytes) }),
              /* @__PURE__ */ a3("div", { class: "dv-col-type dv-muted-cell", children: describeFileType(file.fileName) }),
              /* @__PURE__ */ a3("div", { class: "dv-col-time dv-muted-cell", children: formatDotDate(file.updatedAt) })
            ]
          },
          key
        );
      }) })
    ] }),
    changeModalOpen && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
      if (e3.target === e3.currentTarget) setChangeModalOpen(false);
    }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "420px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u4FEE\u6539\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4", children: [
      /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u4FEE\u6539\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4" }),
          /* @__PURE__ */ a3("div", { class: "home-sub", children: "\u8BF7\u5148\u9A8C\u8BC1\u5F53\u524D\u53E3\u4EE4\uFF0C\u518D\u8BBE\u7F6E\u65B0\u53E3\u4EE4\uFF084~32 \u4F4D\uFF09" })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setChangeModalOpen(false), children: "\u2715" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-vault-form", children: [
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u5F53\u524D\u53E3\u4EE4",
            value: curPass,
            autoFocus: true,
            onInput: (e3) => setCurPass(e3.target.value)
          }
        ),
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u65B0\u53E3\u4EE4\uFF084~32 \u4F4D\uFF09",
            value: newPass,
            onInput: (e3) => setNewPass(e3.target.value)
          }
        ),
        /* @__PURE__ */ a3(
          "input",
          {
            type: "password",
            class: "ui-input",
            placeholder: "\u786E\u8BA4\u65B0\u53E3\u4EE4",
            value: newPassConfirm,
            onInput: (e3) => setNewPassConfirm(e3.target.value),
            onKeyDown: (e3) => {
              if (e3.key === "Enter") void handleChangePasscode();
            }
          }
        ),
        formErr && /* @__PURE__ */ a3("div", { class: "dv-vault-err", children: formErr })
      ] }),
      /* @__PURE__ */ a3("div", { class: "form-actions", children: [
        /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setChangeModalOpen(false), children: "\u53D6\u6D88" }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-btn-blue",
            disabled: submitting,
            onClick: () => void handleChangePasscode(),
            children: "\u4FDD\u5B58\u65B0\u53E3\u4EE4"
          }
        )
      ] })
    ] }) })
  ] });
}

// src/desktop/renderer/FileDetailPreview.tsx
function formatMediaDuration(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return "";
  const total = Math.round(sec);
  const h3 = Math.floor(total / 3600);
  const m3 = Math.floor(total % 3600 / 60);
  const s3 = total % 60;
  const mm = String(m3).padStart(2, "0");
  const ss = String(s3).padStart(2, "0");
  return h3 > 0 ? `${h3}:${mm}:${ss}` : `${mm}:${ss}`;
}
function buildMediaUrl(info) {
  if (!info.mediaToken) return "";
  const encoded = encodeURIComponent(info.mediaToken);
  if (window.fognasDesktop.isBrowserPreview) {
    return `/__daemon/api/files/media?token=${encoded}`;
  }
  const port = info.daemonPort || 14510;
  return `http://127.0.0.1:${port}/api/files/media?token=${encoded}`;
}
function FileDetailPreview({
  file,
  displayName,
  isMac,
  dispatchingHash,
  onDownloadToLocal,
  onToast
}) {
  const [loading, setLoading] = d2(false);
  const [info, setInfo] = d2(null);
  const [errorText2, setErrorText] = d2(null);
  const [mediaMeta, setMediaMeta] = d2("");
  const [imageZoomed, setImageZoomed] = d2(false);
  A2(() => {
    let cancelled = false;
    setMediaMeta("");
    setImageZoomed(false);
    setErrorText(null);
    if (!file.contentHash) {
      setInfo({ available: false, kind: "none", reason: "not_local" });
      setLoading(false);
      return;
    }
    setLoading(true);
    window.fognasDesktop.getLocalPreviewInfo(file.contentHash).then((res) => {
      if (cancelled) return;
      setInfo(res);
    }).catch((err) => {
      if (cancelled) return;
      setErrorText(errorText(err) || "\u9884\u89C8\u52A0\u8F7D\u5931\u8D25");
      setInfo(null);
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [file.contentHash]);
  if (loading) {
    return /* @__PURE__ */ a3("div", { class: "dv-preview-card", children: /* @__PURE__ */ a3("div", { class: "dv-preview-placeholder", children: "\u6B63\u5728\u68C0\u6D4B\u672C\u673A\u53EF\u9884\u89C8\u526F\u672C\u2026" }) });
  }
  if (errorText2) {
    return /* @__PURE__ */ a3("div", { class: "dv-preview-card", children: /* @__PURE__ */ a3("div", { class: "dv-preview-placeholder", children: [
      "\u672C\u673A\u9884\u89C8\u52A0\u8F7D\u5931\u8D25\uFF1A",
      errorText2
    ] }) });
  }
  if (!info || !info.available) {
    const isUnsupported = info?.reason === "unsupported_type";
    return /* @__PURE__ */ a3("div", { class: "dv-preview-card is-compact", children: /* @__PURE__ */ a3("div", { class: "dv-preview-empty-row", children: [
      /* @__PURE__ */ a3("div", { children: [
        /* @__PURE__ */ a3("div", { class: "dv-preview-empty-title", children: isUnsupported ? "\u672C\u673A\u5DF2\u6709\u526F\u672C\uFF08\u6682\u4E0D\u652F\u6301\u6B64\u4E8C\u8FDB\u5236\u683C\u5F0F\u5185\u5D4C\u9884\u89C8\uFF09" : info?.reason === "missing_on_disk" ? "\u672C\u673A\u539F\u8DEF\u5F84\u6587\u4EF6\u5DF2\u79FB\u52A8\u6216\u79FB\u9664\uFF0C\u5F53\u524D\u4EC5\u4E91\u7AEF\u53EF\u8BBF\u95EE" : "\u6B64\u6587\u4EF6\u76EE\u524D\u4EC5\u5B58\u653E\u5728\u4E91\u7AEF\u8BBE\u5907\uFF0C\u5C1A\u672A\u62C9\u53D6\u5230\u672C\u673A" }),
        /* @__PURE__ */ a3("div", { class: "dv-preview-empty-sub", children: isUnsupported ? "\u53EF\u76F4\u63A5\u6253\u5F00\u672C\u673A\u6240\u5728\u76EE\u5F55\uFF0C\u7528\u7CFB\u7EDF\u9ED8\u8BA4\u5E94\u7528\u67E5\u770B\u6216\u89E3\u538B\u3002" : "\u9AD8\u901F\u62C9\u56DE\u672C\u673A\u540E\uFF0C\u89C6\u9891 / \u56FE\u7247 / \u97F3\u9891 / \u6587\u672C\u7C7B\u6587\u4EF6\u5C06\u81EA\u52A8\u5728\u6B64\u5185\u5D4C\u64AD\u653E\u4E0E\u9884\u89C8\u3002" })
      ] }),
      isUnsupported && info.savedPath ? /* @__PURE__ */ a3(
        "button",
        {
          type: "button",
          class: "dv-pill-outline",
          onClick: () => void window.fognasDesktop.revealPath(info.savedPath),
          children: isMac ? "\u5728 Finder \u4E2D\u663E\u793A" : "\u6253\u5F00\u672C\u673A\u4F4D\u7F6E"
        }
      ) : /* @__PURE__ */ a3(
        "button",
        {
          type: "button",
          class: "dv-pill-outline",
          disabled: dispatchingHash === file.contentHash || file.available === false,
          onClick: onDownloadToLocal,
          children: dispatchingHash === file.contentHash ? "\u4E0B\u53D1\u4F20\u8F93\u4E2D\u2026" : "\u4E0B\u8F7D\u5230\u672C\u673A\u5E76\u9884\u89C8"
        }
      )
    ] }) });
  }
  const mediaUrl = buildMediaUrl(info);
  const kindLabel = info.kind === "video" ? "\u672C\u673A\u89C6\u9891\u76F4\u8BFB\u64AD\u653E" : info.kind === "image" ? "\u672C\u673A\u9AD8\u6E05\u56FE\u7247\u9884\u89C8" : info.kind === "audio" ? "\u672C\u673A\u97F3\u9891\u76F4\u8BFB\u64AD\u653E" : "\u672C\u673A\u6587\u672C\u5185\u5BB9\u9884\u89C8";
  return /* @__PURE__ */ a3("div", { class: "dv-preview-card", children: [
    /* @__PURE__ */ a3("div", { class: "dv-preview-head", children: [
      /* @__PURE__ */ a3("div", { class: "dv-preview-head-left", children: [
        /* @__PURE__ */ a3("span", { class: "mini-badge tone-ok", children: kindLabel }),
        mediaMeta && /* @__PURE__ */ a3("span", { class: "dv-preview-meta-chip", children: mediaMeta }),
        info.truncated && /* @__PURE__ */ a3("span", { class: "dv-preview-meta-chip", children: "\u5DF2\u663E\u793A\u524D 128 KB" }),
        info.sizeBytes !== void 0 && /* @__PURE__ */ a3("span", { class: "dv-preview-meta-chip", children: formatBytes(info.sizeBytes) })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-preview-head-right", children: [
        info.kind === "image" && /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "btn-ghost-xs",
            onClick: () => setImageZoomed((z3) => !z3),
            children: imageZoomed ? "\u9002\u5E94\u7A97\u53E3" : "\u539F\u59CB\u5C3A\u5BF8"
          }
        ),
        info.kind === "text" && info.textPreview !== void 0 && /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "btn-ghost-xs",
            onClick: () => {
              window.fognasDesktop.writeClipboard(info.textPreview || "");
              onToast("ok", "\u5DF2\u590D\u5236\u6587\u672C\u9884\u89C8\u5185\u5BB9");
            },
            children: "\u590D\u5236\u6587\u672C"
          }
        ),
        info.savedPath && /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "btn-ghost-xs",
            onClick: () => void window.fognasDesktop.revealPath(info.savedPath),
            children: isMac ? "Finder \u663E\u793A" : "\u6253\u5F00\u672C\u673A\u4F4D\u7F6E"
          }
        )
      ] })
    ] }),
    info.kind === "video" && mediaUrl && /* @__PURE__ */ a3("div", { class: "dv-preview-video-stage", children: /* @__PURE__ */ a3(
      "video",
      {
        class: "dv-preview-video",
        src: mediaUrl,
        controls: true,
        preload: "metadata",
        playsInline: true,
        onLoadedMetadata: (e3) => {
          const el = e3.currentTarget;
          const dims = el.videoWidth && el.videoHeight ? `${el.videoWidth} \xD7 ${el.videoHeight}` : "";
          const dur = formatMediaDuration(el.duration);
          setMediaMeta([dims, dur].filter(Boolean).join(" \xB7 "));
        }
      },
      mediaUrl
    ) }),
    info.kind === "image" && mediaUrl && /* @__PURE__ */ a3(
      "div",
      {
        class: `dv-preview-image-stage ${imageZoomed ? "is-zoomed" : ""}`,
        onClick: () => setImageZoomed((z3) => !z3),
        title: imageZoomed ? "\u70B9\u51FB\u6062\u590D\u9002\u5E94\u7A97\u53E3" : "\u70B9\u51FB\u5207\u6362\u539F\u59CB\u5C3A\u5BF8",
        children: /* @__PURE__ */ a3(
          "img",
          {
            class: "dv-preview-image",
            src: mediaUrl,
            alt: displayName,
            onLoad: (e3) => {
              const el = e3.currentTarget;
              if (el.naturalWidth && el.naturalHeight) {
                setMediaMeta(`${el.naturalWidth} \xD7 ${el.naturalHeight}`);
              }
            }
          },
          mediaUrl
        )
      }
    ),
    info.kind === "audio" && mediaUrl && /* @__PURE__ */ a3("div", { class: "dv-preview-audio-stage", children: /* @__PURE__ */ a3(
      "audio",
      {
        class: "dv-preview-audio",
        src: mediaUrl,
        controls: true,
        preload: "metadata",
        onLoadedMetadata: (e3) => {
          const dur = formatMediaDuration(e3.currentTarget.duration);
          if (dur) setMediaMeta(dur);
        }
      },
      mediaUrl
    ) }),
    info.kind === "text" && /* @__PURE__ */ a3("pre", { class: "dv-preview-code", children: info.textPreview || "(\u7A7A\u6587\u4EF6)" })
  ] });
}
var PRESET_TAGS = ["\u7CBE\u9009", "\u5F85\u526A\u8F91", "\u91CD\u8981\u5F52\u6863", "\u7D20\u6750"];
function FileTagsNotesCard({
  fileKey,
  tags,
  note,
  onSaveTags,
  onSaveNote
}) {
  const [tagInput, setTagInput] = d2("");
  const [noteDraft, setNoteDraft] = d2(note);
  A2(() => {
    setTagInput("");
    setNoteDraft(note);
  }, [fileKey, note]);
  const normalizedDraft = noteDraft.trim();
  const normalizedSaved = note.trim();
  const noteDirty = normalizedDraft !== normalizedSaved;
  const handleAddTag = (raw) => {
    const clean = raw.trim().replace(/^#+/, "").slice(0, 24);
    if (!clean) return;
    if (tags.includes(clean)) {
      setTagInput("");
      return;
    }
    if (tags.length >= 12) return;
    onSaveTags([...tags, clean]);
    setTagInput("");
  };
  const handleRemoveTag = (target) => {
    onSaveTags(tags.filter((t3) => t3 !== target));
  };
  const handleTogglePreset = (preset) => {
    if (tags.includes(preset)) handleRemoveTag(preset);
    else handleAddTag(preset);
  };
  return /* @__PURE__ */ a3("div", { class: "dv-tags-notes-wrap", children: [
    /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", style: { marginTop: "16px" }, children: "\u6807\u7B7E\u4E0E\u68C0\u7D22\u6807\u8BB0" }),
    /* @__PURE__ */ a3("div", { class: "dv-tags-card", children: [
      tags.length > 0 && /* @__PURE__ */ a3("div", { class: "dv-tag-list", children: tags.map((tag) => /* @__PURE__ */ a3("span", { class: "dv-tag-pill", children: [
        /* @__PURE__ */ a3("span", { children: [
          "#",
          tag
        ] }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "dv-tag-remove",
            "aria-label": `\u79FB\u9664\u6807\u7B7E ${tag}`,
            onClick: () => handleRemoveTag(tag),
            children: "\xD7"
          }
        )
      ] }, tag)) }),
      /* @__PURE__ */ a3("div", { class: "dv-tag-input-row", children: [
        /* @__PURE__ */ a3(
          "input",
          {
            class: "ui-input dv-tag-input",
            placeholder: "\u8F93\u5165\u6807\u7B7E\u56DE\u8F66\u6DFB\u52A0\u2026",
            maxLength: 24,
            value: tagInput,
            onInput: (e3) => setTagInput(e3.target.value),
            onKeyDown: (e3) => {
              if (e3.key === "Enter") {
                e3.preventDefault();
                handleAddTag(tagInput);
              }
            }
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "btn-ghost-xs",
            disabled: !tagInput.trim() || tags.length >= 12,
            onClick: () => handleAddTag(tagInput),
            children: "+ \u6DFB\u52A0"
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-tag-presets", children: PRESET_TAGS.map((preset) => {
        const active = tags.includes(preset);
        return /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `dv-tag-preset-btn ${active ? "is-active" : ""}`,
            onClick: () => handleTogglePreset(preset),
            children: [
              active ? "\u2713 " : "+ ",
              preset
            ]
          },
          preset
        );
      }) })
    ] }),
    /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", style: { marginTop: "16px" }, children: "\u6587\u4EF6\u5907\u6CE8" }),
    /* @__PURE__ */ a3("div", { class: "dv-note-card", children: [
      /* @__PURE__ */ a3(
        "textarea",
        {
          class: "ui-input dv-note-textarea",
          rows: 3,
          maxLength: 1e3,
          placeholder: "\u8BB0\u5F55\u6587\u4EF6\u6765\u6E90\u3001\u7528\u9014\u6216\u526A\u8F91\u8BF4\u660E\uFF08\u652F\u6301\u5168\u5C40\u641C\u7D22\u68C0\u7D22\uFF09\u2026",
          value: noteDraft,
          onInput: (e3) => setNoteDraft(e3.target.value),
          onKeyDown: (e3) => {
            if ((e3.ctrlKey || e3.metaKey) && e3.key === "Enter" && noteDirty) {
              e3.preventDefault();
              onSaveNote(normalizedDraft);
            }
          }
        }
      ),
      /* @__PURE__ */ a3("div", { class: "dv-note-foot", children: [
        /* @__PURE__ */ a3("span", { class: "cell-sub", children: noteDirty ? "\u6709\u672A\u4FDD\u5B58\u66F4\u6539 \xB7 Ctrl+Enter \u4FDD\u5B58" : normalizedSaved ? "\u5DF2\u540C\u6B65\u81F3\u672C\u673A\u76EE\u5F55" : "\u53EF\u6DFB\u52A0\u4EFB\u610F\u5907\u6CE8" }),
        /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "6px" }, children: [
          normalizedSaved && /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "btn-ghost-xs",
              onClick: () => {
                setNoteDraft("");
                onSaveNote("");
              },
              children: "\u6E05\u7A7A"
            }
          ),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "btn-ghost-xs",
              disabled: !noteDirty,
              onClick: () => onSaveNote(normalizedDraft),
              children: "\u4FDD\u5B58\u5907\u6CE8"
            }
          )
        ] })
      ] })
    ] })
  ] });
}

// src/desktop/renderer/DriveView.tsx
var VIEW_MODE_STORAGE_KEY = "fognas.drive.viewMode.v1";
function loadJsonStorage(key, fallback) {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return fallback;
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}
function saveJsonStorage(key, value) {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
  } catch {
  }
}
function getFileKey2(file) {
  return file.contentHash || file.fileName;
}
function formatDotDate2(iso) {
  if (!iso) return "--";
  const d3 = new Date(iso);
  if (Number.isNaN(d3.getTime())) {
    return iso.slice(0, 16).replace("T", " ").replace(/-/g, ".");
  }
  const y3 = d3.getFullYear();
  const m3 = String(d3.getMonth() + 1).padStart(2, "0");
  const day = String(d3.getDate()).padStart(2, "0");
  const hh = String(d3.getHours()).padStart(2, "0");
  const mm = String(d3.getMinutes()).padStart(2, "0");
  return `${y3}.${m3}.${day} ${hh}:${mm}`;
}
function formatNetdiskSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return "--";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  return idx === 0 ? `${value} B` : `${value.toFixed(2)} ${units[idx]}`;
}
function formatCapacityCompact(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)}T` : `${gb.toFixed(1)}G`;
}
function matchesCategory(file, cat, starredSet, localHashSet) {
  if (cat === "all" || cat === "recent") return true;
  if (cat === "starred") return starredSet.has(getFileKey2(file));
  if (cat === "local") return Boolean(file.contentHash && localHashSet.has(file.contentHash));
  const visual = inferDriveVisualKind(file.fileName);
  if (cat === "document") return visual === "document" || visual === "pdf" || visual === "code" || file.category === "document";
  if (cat === "image") return visual === "image";
  if (cat === "video") return visual === "video" || file.category === "video";
  if (cat === "archive") return visual === "archive" || file.category === "archive";
  return true;
}
function DriveView({
  driveFiles,
  driveCatalog,
  backupRules,
  meshDevices,
  defaultTargetDevice,
  activeTransfers,
  history,
  health,
  isMac,
  sendTargetDevice,
  dispatchingHash,
  onChangeSendTarget,
  onQuickUpload,
  onDropFiles,
  onFolderChange,
  onDispatchFile,
  onDispatchBatch,
  onOpenDispatchPicker,
  onOpenBatchDispatchPicker,
  onSyncWorkspace,
  onUpdateDriveCatalog,
  onAutoOrganizeDrive,
  onSetupVaultPasscode,
  onVerifyVaultPasscode,
  onAddBackupRule,
  onUpdateBackupRule,
  onDeleteBackupRule,
  onScanBackupRule,
  onProbeCloudAdd,
  onStartCloudAdd,
  onCancelTransfer,
  onNavigateTab,
  onToast
}) {
  const [navStack, setNavStack] = d2([{ kind: "folder", folderId: null }]);
  const [navIndex, setNavIndex] = d2(0);
  const [categoryTab, setCategoryTab] = d2("all");
  const [searchQuery, setSearchQuery] = d2("");
  const [sortField, setSortField] = d2("updatedAt");
  const [sortDir, setSortDir] = d2("desc");
  const [viewMode, setViewMode] = d2(() => {
    const saved = loadJsonStorage(VIEW_MODE_STORAGE_KEY, "list");
    return saved === "grid" ? "grid" : "list";
  });
  const folders = driveCatalog?.folders ?? [];
  const fileFolderMap = driveCatalog?.fileFolders ?? {};
  const starredKeys = driveCatalog?.starredKeys ?? [];
  const fileAliases = driveCatalog?.fileAliases ?? {};
  const fileNotes = driveCatalog?.fileNotes ?? {};
  const fileTags = driveCatalog?.fileTags ?? {};
  const trashedMap = driveCatalog?.trashedFiles ?? {};
  const purgedKeys = driveCatalog?.purgedKeys ?? [];
  const vaultKeys = driveCatalog?.vaultKeys ?? [];
  const hasVaultPasscode = Boolean(driveCatalog?.hasVaultPasscode);
  const purgedSet = w2(() => new Set(purgedKeys), [purgedKeys]);
  const vaultSet = w2(() => new Set(vaultKeys), [vaultKeys]);
  const activeDriveFiles = w2(
    () => driveFiles.filter((f4) => {
      const k2 = getFileKey2(f4);
      return !purgedSet.has(k2) && !trashedMap[k2] && !vaultSet.has(k2);
    }),
    [driveFiles, purgedSet, trashedMap, vaultSet]
  );
  const trashedDriveFiles = w2(
    () => driveFiles.filter((f4) => {
      const k2 = getFileKey2(f4);
      return !purgedSet.has(k2) && Boolean(trashedMap[k2]);
    }).sort((a4, b2) => {
      const ta = trashedMap[getFileKey2(a4)]?.trashedAt || a4.updatedAt;
      const tb = trashedMap[getFileKey2(b2)]?.trashedAt || b2.updatedAt;
      return new Date(tb).getTime() - new Date(ta).getTime();
    }),
    [driveFiles, purgedSet, trashedMap]
  );
  const vaultDriveFiles = w2(
    () => driveFiles.filter((f4) => {
      const k2 = getFileKey2(f4);
      return !purgedSet.has(k2) && !trashedMap[k2] && vaultSet.has(k2);
    }),
    [driveFiles, purgedSet, trashedMap, vaultSet]
  );
  const [vaultUnlocked, setVaultUnlocked] = d2(false);
  const [pendingVaultKeys, setPendingVaultKeys] = d2(null);
  const [backupModalOpen, setBackupModalOpen] = d2(false);
  const [cloudAddModalOpen, setCloudAddModalOpen] = d2(false);
  const activeCloudAddCount = w2(
    () => activeTransfers.filter((t3) => Boolean(t3.sourceUrl)).length,
    [activeTransfers]
  );
  const getDisplayName = (file) => {
    const alias = fileAliases[getFileKey2(file)];
    return alias && alias.trim() ? alias.trim() : file.fileName;
  };
  const [selectedIds, setSelectedIds] = d2(/* @__PURE__ */ new Set());
  const [syncing, setSyncing] = d2(false);
  const [organizing, setOrganizing] = d2(false);
  const [isDragOver, setIsDragOver] = d2(false);
  const [dragPayload, setDragPayload] = d2(null);
  const [dropTargetId, setDropTargetId] = d2(null);
  const [sortMenuOpen, setSortMenuOpen] = d2(false);
  const [openRowMenuId, setOpenRowMenuId] = d2(null);
  const [contextMenu, setContextMenu] = d2(null);
  const [newFolderOpen, setNewFolderOpen] = d2(false);
  const [newFolderParentId, setNewFolderParentId] = d2(null);
  const [newFolderName, setNewFolderName] = d2("");
  const [renameFolderTarget, setRenameFolderTarget] = d2(null);
  const [renameFolderValue, setRenameFolderValue] = d2("");
  const [renameFileTarget, setRenameFileTarget] = d2(null);
  const [renameFileValue, setRenameFileValue] = d2("");
  const [moveFileKeys, setMoveFileKeys] = d2(null);
  const [moveDestFolderId, setMoveDestFolderId] = d2("__root__");
  const currentLoc = navStack[navIndex] ?? { kind: "folder", folderId: null };
  const currentFolderId = currentLoc.kind === "folder" ? currentLoc.folderId : null;
  const starredSet = w2(() => new Set(starredKeys), [starredKeys]);
  const folderById = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const f4 of folders) map.set(f4.id, f4);
    return map;
  }, [folders]);
  A2(() => {
    const fname = currentFolderId ? folderById.get(currentFolderId)?.name ?? null : null;
    onFolderChange?.(currentFolderId, fname);
  }, [currentFolderId, folderById, onFolderChange]);
  const fileByKey = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const f4 of driveFiles) map.set(getFileKey2(f4), f4);
    return map;
  }, [driveFiles]);
  const historyByHash = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const h3 of history) {
      if (h3.contentHash && !map.has(h3.contentHash)) {
        map.set(h3.contentHash, h3);
      }
    }
    return map;
  }, [history]);
  const localHashSet = w2(() => {
    const set = /* @__PURE__ */ new Set();
    for (const h3 of history) {
      if (h3.status === "completed" && h3.savedPath && h3.contentHash) {
        set.add(h3.contentHash);
      }
    }
    return set;
  }, [history]);
  A2(() => {
    const onGlobalClick = () => {
      setSortMenuOpen(false);
      setOpenRowMenuId(null);
      setContextMenu(null);
    };
    window.addEventListener("click", onGlobalClick);
    return () => {
      window.removeEventListener("click", onGlobalClick);
    };
  }, []);
  const persistFolders = (next) => {
    void onUpdateDriveCatalog({ folders: next });
  };
  const persistFileFolderMap = (next) => {
    void onUpdateDriveCatalog({ fileFolders: next });
  };
  const toggleStar = (fileKey, label) => {
    const exists = starredKeys.includes(fileKey);
    const next = exists ? starredKeys.filter((k2) => k2 !== fileKey) : [fileKey, ...starredKeys];
    void onUpdateDriveCatalog({ starredKeys: next });
    if (label) {
      onToast("info", exists ? `\u5DF2\u53D6\u6D88\u5FEB\u6377\u8BBF\u95EE\uFF1A${label}` : `\u5DF2\u52A0\u5165\u5FEB\u6377\u8BBF\u95EE\uFF1A${label}`);
    }
  };
  const handleOrganizeClick = async () => {
    setOrganizing(true);
    try {
      await onAutoOrganizeDrive();
    } finally {
      window.setTimeout(() => setOrganizing(false), 240);
    }
  };
  const collectSubtreeFolderIds = (rootFolderId) => {
    const ids = /* @__PURE__ */ new Set([rootFolderId]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const f4 of folders) {
        if (f4.parentId && ids.has(f4.parentId) && !ids.has(f4.id)) {
          ids.add(f4.id);
          changed = true;
        }
      }
    }
    return ids;
  };
  A2(() => {
    if (!vaultUnlocked) return;
    const timer = window.setTimeout(() => {
      setVaultUnlocked(false);
      onToast("info", "\u9690\u85CF\u7A7A\u95F4\u5DF2\u8D85\u65F6\u81EA\u52A8\u9501\u5B9A");
    }, 5 * 60 * 1e3);
    return () => window.clearTimeout(timer);
  }, [vaultUnlocked]);
  const handleMoveToTrash = (fileKeys) => {
    const unique = [...new Set(fileKeys)].filter((k2) => Boolean(k2) && !trashedMap[k2]);
    if (unique.length === 0) return;
    const nowIso = (/* @__PURE__ */ new Date()).toISOString();
    const nextTrashed = { ...trashedMap };
    const nextStarred = starredKeys.filter((k2) => !unique.includes(k2));
    const nextVault = vaultKeys.filter((k2) => !unique.includes(k2));
    for (const k2 of unique) {
      nextTrashed[k2] = {
        trashedAt: nowIso,
        previousFolderId: fileFolderMap[k2] ?? null
      };
    }
    void onUpdateDriveCatalog({
      trashedFiles: nextTrashed,
      starredKeys: nextStarred,
      vaultKeys: nextVault
    });
    setSelectedIds(/* @__PURE__ */ new Set());
    if (currentLoc.kind === "file" && unique.includes(currentLoc.fileKey)) {
      goBack();
    }
    onToast("info", `\u5DF2\u5C06 ${unique.length} \u4E2A\u6587\u4EF6\u79FB\u5165\u56DE\u6536\u7AD9\uFF08\u53EF\u968F\u65F6\u8FD8\u539F\uFF09`);
  };
  const handleRestoreFromTrash = (fileKeys) => {
    if (fileKeys.length === 0) return;
    const nextTrashed = { ...trashedMap };
    const nextFoldersMap = { ...fileFolderMap };
    let restored = 0;
    for (const k2 of fileKeys) {
      const meta = nextTrashed[k2];
      if (!meta) continue;
      delete nextTrashed[k2];
      if (meta.previousFolderId && folderById.has(meta.previousFolderId)) {
        nextFoldersMap[k2] = meta.previousFolderId;
      }
      restored += 1;
    }
    if (restored === 0) return;
    void onUpdateDriveCatalog({ trashedFiles: nextTrashed, fileFolders: nextFoldersMap });
    onToast("ok", `\u5DF2\u8FD8\u539F ${restored} \u4E2A\u6587\u4EF6\u5230\u539F\u76EE\u5F55`);
  };
  const handlePurgeFromTrash = (fileKeys) => {
    if (fileKeys.length === 0) return;
    const nextTrashed = { ...trashedMap };
    const nextPurged = new Set(purgedKeys);
    for (const k2 of fileKeys) {
      delete nextTrashed[k2];
      nextPurged.add(k2);
    }
    void onUpdateDriveCatalog({ trashedFiles: nextTrashed, purgedKeys: [...nextPurged] });
    onToast("info", `\u5DF2\u4ECE\u4E91\u76D8\u76EE\u5F55\u5F7B\u5E95\u6E05\u9664 ${fileKeys.length} \u4E2A\u9879\u76EE\uFF08\u4E0D\u5F71\u54CD NAS \u7269\u7406\u5907\u4EFD\uFF09`);
  };
  const handleRestoreAllPurged = () => {
    if (purgedKeys.length === 0) return;
    const count = purgedKeys.length;
    void onUpdateDriveCatalog({ purgedKeys: [] });
    onToast("ok", `\u5DF2\u6062\u590D ${count} \u9879\u5DF2\u9690\u85CF\u7684\u4E91\u76D8\u8BB0\u5F55`);
  };
  const handleMoveToVault = (fileKeys) => {
    const unique = [...new Set(fileKeys)].filter((k2) => Boolean(k2) && !vaultSet.has(k2));
    if (unique.length === 0) return;
    if (!hasVaultPasscode) {
      setPendingVaultKeys(unique);
      setCategoryTab("vault");
      pushLocation({ kind: "folder", folderId: null });
      onToast("info", "\u8BF7\u5148\u4E3A\u9690\u85CF\u7A7A\u95F4\u8BBE\u7F6E\u72EC\u7ACB\u53E3\u4EE4\uFF0C\u8BBE\u7F6E\u540E\u5C06\u81EA\u52A8\u79FB\u5165\u6240\u9009\u6587\u4EF6");
      return;
    }
    const nextVault = [.../* @__PURE__ */ new Set([...vaultKeys, ...unique])];
    const nextStarred = starredKeys.filter((k2) => !unique.includes(k2));
    const nextTrashed = { ...trashedMap };
    for (const k2 of unique) delete nextTrashed[k2];
    void onUpdateDriveCatalog({
      vaultKeys: nextVault,
      starredKeys: nextStarred,
      trashedFiles: nextTrashed
    });
    setSelectedIds(/* @__PURE__ */ new Set());
    if (currentLoc.kind === "file" && unique.includes(currentLoc.fileKey) && !vaultUnlocked) {
      goBack();
    }
    onToast("ok", `\u5DF2\u5C06 ${unique.length} \u4E2A\u6587\u4EF6\u79FB\u5165\u9690\u85CF\u7A7A\u95F4`);
  };
  const handleRemoveFromVault = (fileKeys) => {
    if (fileKeys.length === 0) return;
    const removeSet = new Set(fileKeys);
    const nextVault = vaultKeys.filter((k2) => !removeSet.has(k2));
    void onUpdateDriveCatalog({ vaultKeys: nextVault });
    if (currentLoc.kind === "file" && removeSet.has(currentLoc.fileKey)) {
      goBack();
    }
    onToast("ok", `\u5DF2\u5C06 ${fileKeys.length} \u4E2A\u6587\u4EF6\u79FB\u51FA\u9690\u85CF\u7A7A\u95F4`);
  };
  const collectFilesInFolder = (folderId) => {
    const subtree = collectSubtreeFolderIds(folderId);
    return activeDriveFiles.filter((file) => {
      const assigned = fileFolderMap[getFileKey2(file)];
      return Boolean(assigned && subtree.has(assigned));
    });
  };
  const isFolderDescendant = (candidateId, ancestorId) => {
    let cursor = candidateId;
    const seen = /* @__PURE__ */ new Set();
    while (cursor && !seen.has(cursor)) {
      if (cursor === ancestorId) return true;
      seen.add(cursor);
      cursor = folderById.get(cursor)?.parentId ?? null;
    }
    return false;
  };
  const folderStatsById = w2(() => {
    const stats = /* @__PURE__ */ new Map();
    for (const f4 of folders) {
      stats.set(f4.id, { count: 0, availableCount: 0, totalBytes: 0, latestAt: f4.createdAt });
    }
    for (const file of activeDriveFiles) {
      let cursor = fileFolderMap[getFileKey2(file)] ?? null;
      const seen = /* @__PURE__ */ new Set();
      while (cursor && !seen.has(cursor)) {
        seen.add(cursor);
        const cur = stats.get(cursor);
        if (cur) {
          cur.count += 1;
          if (file.available !== false) cur.availableCount += 1;
          cur.totalBytes += file.sizeBytes;
          if (file.updatedAt && file.updatedAt > cur.latestAt) {
            cur.latestAt = file.updatedAt;
          }
        }
        cursor = folderById.get(cursor)?.parentId ?? null;
      }
    }
    return stats;
  }, [folders, activeDriveFiles, fileFolderMap, folderById]);
  const openContextMenu = (e3, target) => {
    e3.preventDefault();
    e3.stopPropagation();
    setSortMenuOpen(false);
    setOpenRowMenuId(null);
    const rowId = target.kind === "folder" ? `folder:${target.folder.id}` : `file:${getFileKey2(target.file)}`;
    if (!selectedIds.has(rowId)) {
      setSelectedIds(/* @__PURE__ */ new Set([rowId]));
    }
    const menuW = 204;
    const menuH = target.kind === "folder" ? 260 : 300;
    const x2 = Math.max(8, Math.min(e3.clientX, window.innerWidth - menuW - 8));
    const y3 = Math.max(8, Math.min(e3.clientY, window.innerHeight - menuH - 8));
    setContextMenu({ x: x2, y: y3, target });
  };
  const handleDownloadFolder = (folder) => {
    const files = collectFilesInFolder(folder.id).filter((f4) => f4.available !== false);
    if (files.length === 0) {
      onToast("info", `\u6587\u4EF6\u5939\u300C${folder.name}\u300D\u4E2D\u6CA1\u6709\u53EF\u4E0B\u8F7D\u7684\u6587\u4EF6`);
      return;
    }
    if (!health?.nodeId) {
      onToast("err", "\u5F53\u524D\u8BBE\u5907\u5C1A\u672A\u5C31\u7EEA");
      return;
    }
    onDispatchBatch(files, health.nodeId, "\u672C\u673A");
  };
  const handleSendFolder = (folder) => {
    const files = collectFilesInFolder(folder.id).filter((f4) => f4.available !== false);
    if (files.length === 0) {
      onToast("info", `\u6587\u4EF6\u5939\u300C${folder.name}\u300D\u4E2D\u6CA1\u6709\u53EF\u53D1\u9001\u7684\u6587\u4EF6`);
      return;
    }
    onOpenBatchDispatchPicker(`\u6587\u4EF6\u5939\u300C${folder.name}\u300D`, files);
  };
  const startDragFile = (e3, fileKey) => {
    const rowId = `file:${fileKey}`;
    const draggedFileKeys = selectedIds.has(rowId) ? Array.from(selectedIds).filter((id) => id.startsWith("file:")).map((id) => id.slice(5)) : [fileKey];
    const draggedFolderIds = selectedIds.has(rowId) ? Array.from(selectedIds).filter((id) => id.startsWith("folder:")).map((id) => id.slice(7)) : [];
    const payload = { fileKeys: draggedFileKeys, folderIds: draggedFolderIds };
    setDragPayload(payload);
    if (e3.dataTransfer) {
      e3.dataTransfer.effectAllowed = "move";
      e3.dataTransfer.setData("application/x-fognas-drive-move", JSON.stringify(payload));
    }
  };
  const startDragFolder = (e3, folderId) => {
    const rowId = `folder:${folderId}`;
    const draggedFolderIds = selectedIds.has(rowId) ? Array.from(selectedIds).filter((id) => id.startsWith("folder:")).map((id) => id.slice(7)) : [folderId];
    const draggedFileKeys = selectedIds.has(rowId) ? Array.from(selectedIds).filter((id) => id.startsWith("file:")).map((id) => id.slice(5)) : [];
    const payload = { fileKeys: draggedFileKeys, folderIds: draggedFolderIds };
    setDragPayload(payload);
    if (e3.dataTransfer) {
      e3.dataTransfer.effectAllowed = "move";
      e3.dataTransfer.setData("application/x-fognas-drive-move", JSON.stringify(payload));
    }
  };
  const endInternalDrag = () => {
    setDragPayload(null);
    setDropTargetId(null);
  };
  const handleDropIntoFolder = (e3, destFolderId) => {
    if (!dragPayload) return;
    e3.preventDefault();
    e3.stopPropagation();
    const { fileKeys, folderIds } = dragPayload;
    endInternalDrag();
    const nextMap = { ...fileFolderMap };
    let movedFiles = 0;
    for (const key of fileKeys) {
      const prev = nextMap[key] ?? null;
      if (prev === destFolderId) continue;
      if (destFolderId === null) delete nextMap[key];
      else nextMap[key] = destFolderId;
      movedFiles += 1;
    }
    let movedFolders = 0;
    const nextFolders = folders.map((f4) => {
      if (!folderIds.includes(f4.id)) return f4;
      if (destFolderId && isFolderDescendant(destFolderId, f4.id)) return f4;
      if (f4.parentId === destFolderId) return f4;
      movedFolders += 1;
      return { ...f4, parentId: destFolderId };
    });
    if (movedFiles === 0 && movedFolders === 0) return;
    void onUpdateDriveCatalog({ folders: nextFolders, fileFolders: nextMap });
    setSelectedIds(/* @__PURE__ */ new Set());
    const destName = destFolderId ? folderById.get(destFolderId)?.name || "\u76EE\u6807\u6587\u4EF6\u5939" : "\u5168\u90E8\u6587\u4EF6\u6839\u76EE\u5F55";
    const total = movedFiles + movedFolders;
    onToast("ok", `\u5DF2\u5C06 ${total} \u9879\u79FB\u5165\u300C${destName}\u300D`);
  };
  const pushLocation = (loc) => {
    setSelectedIds(/* @__PURE__ */ new Set());
    setOpenRowMenuId(null);
    setNavStack((prev) => {
      const trimmed = prev.slice(0, navIndex + 1);
      const last = trimmed[trimmed.length - 1];
      if (JSON.stringify(last) === JSON.stringify(loc)) return trimmed;
      return [...trimmed, loc];
    });
    setNavIndex((prev) => {
      const last = navStack[prev];
      if (JSON.stringify(last) === JSON.stringify(loc)) return prev;
      return prev + 1;
    });
  };
  const canGoBack = navIndex > 0;
  const canGoForward = navIndex < navStack.length - 1;
  const goBack = () => {
    if (!canGoBack) return;
    setSelectedIds(/* @__PURE__ */ new Set());
    setNavIndex((i3) => Math.max(0, i3 - 1));
  };
  const goForward = () => {
    if (!canGoForward) return;
    setSelectedIds(/* @__PURE__ */ new Set());
    setNavIndex((i3) => Math.min(navStack.length - 1, i3 + 1));
  };
  const handleRefresh = async () => {
    setSyncing(true);
    try {
      await onSyncWorkspace();
    } finally {
      window.setTimeout(() => setSyncing(false), 320);
    }
  };
  const handleSetViewMode = (mode) => {
    setViewMode(mode);
    saveJsonStorage(VIEW_MODE_STORAGE_KEY, mode);
  };
  const handleCreateFolder = () => {
    const trimmed = newFolderName.trim();
    if (!trimmed) {
      onToast("err", "\u8BF7\u8F93\u5165\u6587\u4EF6\u5939\u540D\u79F0");
      return;
    }
    const parentId = newFolderParentId;
    const duplicate = folders.some(
      (f4) => f4.parentId === parentId && f4.name.toLowerCase() === trimmed.toLowerCase()
    );
    if (duplicate) {
      onToast("err", "\u5F53\u524D\u76EE\u5F55\u5DF2\u5B58\u5728\u540C\u540D\u6587\u4EF6\u5939");
      return;
    }
    const created = {
      id: `fld_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
      name: trimmed,
      parentId,
      createdAt: (/* @__PURE__ */ new Date()).toISOString()
    };
    persistFolders([created, ...folders]);
    setNewFolderName("");
    setNewFolderOpen(false);
    if (currentLoc.kind !== "folder") {
      setCategoryTab("all");
      pushLocation({ kind: "folder", folderId: parentId });
    }
    onToast("ok", `\u5DF2\u521B\u5EFA\u6587\u4EF6\u5939\u300C${trimmed}\u300D`);
  };
  const handleRenameFolder = () => {
    if (!renameFolderTarget) return;
    const trimmed = renameFolderValue.trim();
    if (!trimmed) {
      onToast("err", "\u6587\u4EF6\u5939\u540D\u79F0\u4E0D\u80FD\u4E3A\u7A7A");
      return;
    }
    persistFolders(
      folders.map((f4) => f4.id === renameFolderTarget.id ? { ...f4, name: trimmed } : f4)
    );
    setRenameFolderTarget(null);
    onToast("ok", `\u5DF2\u91CD\u547D\u540D\u4E3A\u300C${trimmed}\u300D`);
  };
  const handleRenameFile = () => {
    if (!renameFileTarget) return;
    const key = getFileKey2(renameFileTarget);
    const trimmed = renameFileValue.trim();
    const nextAliases = { ...fileAliases };
    if (!trimmed || trimmed === renameFileTarget.fileName) {
      delete nextAliases[key];
      void onUpdateDriveCatalog({ fileAliases: nextAliases });
      setRenameFileTarget(null);
      onToast("info", "\u5DF2\u6062\u590D\u539F\u6587\u4EF6\u540D\u663E\u793A");
      return;
    }
    nextAliases[key] = trimmed;
    void onUpdateDriveCatalog({ fileAliases: nextAliases });
    setRenameFileTarget(null);
    onToast("ok", `\u5DF2\u5C06\u663E\u793A\u540D\u4FEE\u6539\u4E3A\u300C${trimmed}\u300D`);
  };
  const handleDeleteFolder = (folder) => {
    const nextFolders = folders.filter((f4) => f4.id !== folder.id).map((f4) => f4.parentId === folder.id ? { ...f4, parentId: folder.parentId } : f4);
    const nextMap = { ...fileFolderMap };
    for (const [k2, fid] of Object.entries(nextMap)) {
      if (fid === folder.id) {
        if (folder.parentId) nextMap[k2] = folder.parentId;
        else delete nextMap[k2];
      }
    }
    void onUpdateDriveCatalog({ folders: nextFolders, fileFolders: nextMap });
    setSelectedIds((prev) => {
      const copy = new Set(prev);
      copy.delete(`folder:${folder.id}`);
      return copy;
    });
    if (currentLoc.kind === "folder" && currentLoc.folderId === folder.id) {
      pushLocation({ kind: "folder", folderId: folder.parentId });
    }
    onToast("info", `\u5DF2\u79FB\u9664\u865A\u62DF\u6587\u4EF6\u5939\u300C${folder.name}\u300D\uFF08\u4E91\u7AEF\u6587\u4EF6\u5DF2\u4FDD\u7559\u5728\u7236\u76EE\u5F55\uFF09`);
  };
  const handleConfirmMoveFiles = () => {
    if (!moveFileKeys || moveFileKeys.length === 0) return;
    const nextMap = { ...fileFolderMap };
    for (const key of moveFileKeys) {
      if (moveDestFolderId === "__root__") {
        delete nextMap[key];
      } else {
        nextMap[key] = moveDestFolderId;
      }
    }
    persistFileFolderMap(nextMap);
    const destLabel = moveDestFolderId === "__root__" ? "\u5168\u90E8\u6587\u4EF6\u6839\u76EE\u5F55" : folderById.get(moveDestFolderId)?.name || "\u76EE\u6807\u6587\u4EF6\u5939";
    setMoveFileKeys(null);
    setSelectedIds(/* @__PURE__ */ new Set());
    onToast("ok", `\u5DF2\u5C06 ${moveFileKeys.length} \u4E2A\u6587\u4EF6\u79FB\u81F3\u300C${destLabel}\u300D`);
  };
  const folderBreadcrumbs = w2(() => {
    let cursorId = null;
    if (currentLoc.kind === "folder") {
      cursorId = currentLoc.folderId;
    } else if (currentLoc.kind === "file") {
      cursorId = fileFolderMap[currentLoc.fileKey] ?? null;
    }
    const chain = [];
    const seen = /* @__PURE__ */ new Set();
    while (cursorId && !seen.has(cursorId)) {
      seen.add(cursorId);
      const node = folderById.get(cursorId);
      if (!node) break;
      chain.unshift(node);
      cursorId = node.parentId;
    }
    return chain;
  }, [currentLoc, fileFolderMap, folderById]);
  const recentFiles = w2(() => {
    return [...activeDriveFiles].sort((a4, b2) => new Date(b2.updatedAt).getTime() - new Date(a4.updatedAt).getTime()).slice(0, 4);
  }, [activeDriveFiles]);
  const isRootOverview = currentLoc.kind === "folder" && currentLoc.folderId === null && categoryTab === "all" && searchQuery.trim() === "";
  const visibleFolders = w2(() => {
    const q2 = searchQuery.trim().toLowerCase();
    if (currentLoc.kind !== "folder") return [];
    if (categoryTab !== "all") return [];
    const matched = q2 ? folders.filter((f4) => f4.name.toLowerCase().includes(q2)) : folders.filter((f4) => f4.parentId === currentLoc.folderId);
    return [...matched].sort((a4, b2) => {
      const mul = sortDir === "asc" ? 1 : -1;
      if (sortField === "name") return a4.name.localeCompare(b2.name, "zh-CN") * mul;
      return (new Date(a4.createdAt).getTime() - new Date(b2.createdAt).getTime()) * mul;
    });
  }, [folders, currentLoc, categoryTab, searchQuery, sortField, sortDir]);
  const visibleFiles = w2(() => {
    if (categoryTab === "trash" || categoryTab === "vault") return [];
    const q2 = searchQuery.trim().toLowerCase();
    let list = activeDriveFiles.filter((file) => {
      const key = getFileKey2(file);
      if (!matchesCategory(file, categoryTab, starredSet, localHashSet)) return false;
      if (q2) {
        const noteText = (fileNotes[key] || "").toLowerCase();
        const tagText = (fileTags[key] || []).join(" ").toLowerCase();
        return getDisplayName(file).toLowerCase().includes(q2) || file.fileName.toLowerCase().includes(q2) || file.contentHash.toLowerCase().includes(q2) || file.storedOnLabel.toLowerCase().includes(q2) || noteText.includes(q2) || tagText.includes(q2);
      }
      if (currentLoc.kind === "device") {
        return file.storedOnLabel === currentLoc.deviceLabel;
      }
      if (categoryTab !== "all") {
        return true;
      }
      const assigned = fileFolderMap[key] ?? null;
      const validAssigned = assigned && folderById.has(assigned) ? assigned : null;
      return validAssigned === currentFolderId;
    });
    list = [...list].sort((a4, b2) => {
      const mul = sortDir === "asc" ? 1 : -1;
      if (sortField === "name") return a4.fileName.localeCompare(b2.fileName, "zh-CN") * mul;
      if (sortField === "size") return (a4.sizeBytes - b2.sizeBytes) * mul;
      return (new Date(a4.updatedAt).getTime() - new Date(b2.updatedAt).getTime()) * mul;
    });
    return list;
  }, [
    activeDriveFiles,
    categoryTab,
    starredSet,
    localHashSet,
    searchQuery,
    currentLoc,
    fileFolderMap,
    folderById,
    currentFolderId,
    sortField,
    sortDir,
    fileNotes,
    fileTags,
    fileAliases
  ]);
  const totalVisibleCount = visibleFolders.length + visibleFiles.length;
  const allVisibleRowIds = w2(
    () => [
      ...visibleFolders.map((f4) => `folder:${f4.id}`),
      ...visibleFiles.map((f4) => `file:${getFileKey2(f4)}`)
    ],
    [visibleFolders, visibleFiles]
  );
  const allChecked = totalVisibleCount > 0 && allVisibleRowIds.every((id) => selectedIds.has(id));
  const toggleSelectAll = () => {
    if (allChecked) {
      setSelectedIds(/* @__PURE__ */ new Set());
    } else {
      setSelectedIds(new Set(allVisibleRowIds));
    }
  };
  const toggleSelectOne = (rowId) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(rowId)) next.delete(rowId);
      else next.add(rowId);
      return next;
    });
  };
  const selectedFiles = w2(() => {
    const out = [];
    for (const id of selectedIds) {
      if (id.startsWith("file:")) {
        const file = fileByKey.get(id.slice(5));
        if (file) out.push(file);
      }
    }
    return out;
  }, [selectedIds, fileByKey]);
  const selectedFolderObjects = w2(() => {
    const out = [];
    for (const id of selectedIds) {
      if (id.startsWith("folder:")) {
        const folder = folderById.get(id.slice(7));
        if (folder) out.push(folder);
      }
    }
    return out;
  }, [selectedIds, folderById]);
  const selectedAllDispatchFiles = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const f4 of selectedFiles) {
      if (f4.available !== false) map.set(getFileKey2(f4), f4);
    }
    for (const fld of selectedFolderObjects) {
      for (const f4 of collectFilesInFolder(fld.id)) {
        if (f4.available !== false) map.set(getFileKey2(f4), f4);
      }
    }
    return [...map.values()];
  }, [selectedFiles, selectedFolderObjects, driveFiles, fileFolderMap, folders]);
  A2(() => {
    const onKeyDown = (e3) => {
      const target = e3.target;
      const isEditingText = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement || Boolean(target?.isContentEditable);
      if (e3.key === "Escape") {
        if (contextMenu || sortMenuOpen || openRowMenuId || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
          setContextMenu(null);
          setSortMenuOpen(false);
          setOpenRowMenuId(null);
          setNewFolderOpen(false);
          setRenameFolderTarget(null);
          setRenameFileTarget(null);
          setMoveFileKeys(null);
          setBackupModalOpen(false);
          setCloudAddModalOpen(false);
        } else if (selectedIds.size > 0) {
          setSelectedIds(/* @__PURE__ */ new Set());
        }
        return;
      }
      if (isEditingText || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
        return;
      }
      if ((e3.ctrlKey || e3.metaKey) && e3.key.toLowerCase() === "a") {
        if (currentLoc.kind !== "file" && allVisibleRowIds.length > 0) {
          e3.preventDefault();
          setSelectedIds(new Set(allVisibleRowIds));
        }
        return;
      }
      if (e3.key === "Backspace") {
        if (currentLoc.kind === "file") {
          e3.preventDefault();
          goBack();
        } else if (currentLoc.kind === "device") {
          e3.preventDefault();
          pushLocation({ kind: "folder", folderId: null });
        } else if (currentLoc.kind === "folder" && currentLoc.folderId !== null) {
          e3.preventDefault();
          const parentId = folderById.get(currentLoc.folderId)?.parentId ?? null;
          pushLocation({ kind: "folder", folderId: parentId });
        }
        return;
      }
      if (e3.key === "F2" && selectedIds.size === 1) {
        e3.preventDefault();
        const [onlyId] = Array.from(selectedIds);
        if (onlyId.startsWith("folder:")) {
          const fld = folderById.get(onlyId.slice(7));
          if (fld) {
            setRenameFolderTarget(fld);
            setRenameFolderValue(fld.name);
          }
        } else if (onlyId.startsWith("file:")) {
          const f4 = fileByKey.get(onlyId.slice(5));
          if (f4) {
            setRenameFileTarget(f4);
            setRenameFileValue(getDisplayName(f4));
          }
        }
        return;
      }
      if (e3.key === "Delete" && selectedIds.size > 0 && currentLoc.kind !== "file" && categoryTab !== "trash") {
        e3.preventDefault();
        const keysToTrash = /* @__PURE__ */ new Set();
        for (const f4 of selectedFiles) keysToTrash.add(getFileKey2(f4));
        for (const fld of selectedFolderObjects) {
          for (const f4 of collectFilesInFolder(fld.id)) keysToTrash.add(getFileKey2(f4));
        }
        if (keysToTrash.size > 0) {
          handleMoveToTrash([...keysToTrash]);
        }
        return;
      }
      if (e3.key === "Enter" && selectedIds.size === 1 && currentLoc.kind !== "file") {
        e3.preventDefault();
        const [onlyId] = Array.from(selectedIds);
        if (onlyId.startsWith("folder:")) {
          pushLocation({ kind: "folder", folderId: onlyId.slice(7) });
        } else if (onlyId.startsWith("file:")) {
          pushLocation({
            kind: "file",
            fileKey: onlyId.slice(5),
            fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : void 0
          });
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    contextMenu,
    sortMenuOpen,
    openRowMenuId,
    newFolderOpen,
    renameFolderTarget,
    renameFileTarget,
    moveFileKeys,
    backupModalOpen,
    selectedIds,
    currentLoc,
    allVisibleRowIds,
    folderById,
    fileByKey,
    navIndex
  ]);
  const handleSortHeaderClick = (field) => {
    if (sortField === field) {
      setSortDir((d3) => d3 === "desc" ? "asc" : "desc");
    } else {
      setSortField(field);
      setSortDir(field === "name" ? "asc" : "desc");
    }
  };
  const handleBatchDownload = async () => {
    if (selectedAllDispatchFiles.length === 0) return;
    if (!health?.nodeId) {
      onToast("err", "\u5F53\u524D\u8BBE\u5907\u5C1A\u672A\u5C31\u7EEA");
      return;
    }
    onDispatchBatch(selectedAllDispatchFiles, health.nodeId, "\u672C\u673A");
    setSelectedIds(/* @__PURE__ */ new Set());
  };
  const handleCopyHash = (hash) => {
    try {
      window.fognasDesktop.writeClipboard(hash);
      onToast("ok", "\u5DF2\u590D\u5236 SHA-256 \u6821\u9A8C\u6307\u7EB9");
    } catch {
      onToast("err", "\u590D\u5236\u5931\u8D25");
    }
  };
  const activeFile = currentLoc.kind === "file" ? fileByKey.get(currentLoc.fileKey) ?? null : null;
  const activeFileKey = activeFile ? getFileKey2(activeFile) : "";
  const activeFileInVault = activeFile ? vaultSet.has(activeFileKey) : false;
  const activeFileHistory = activeFile?.contentHash ? historyByHash.get(activeFile.contentHash) ?? null : null;
  const activeFileTransfer = activeFile ? activeTransfers.find((t3) => t3.contentHash === activeFile.contentHash || t3.fileName === activeFile.fileName) ?? null : null;
  const detailContextFiles = w2(() => {
    if (!activeFile) return [];
    const activeKey = getFileKey2(activeFile);
    let list;
    if (vaultSet.has(activeKey)) {
      list = [...vaultDriveFiles];
    } else if (currentLoc.kind === "file" && currentLoc.fromDeviceLabel) {
      list = activeDriveFiles.filter((f4) => f4.storedOnLabel === currentLoc.fromDeviceLabel);
    } else {
      const parentFid = fileFolderMap[activeKey] ?? null;
      list = activeDriveFiles.filter((f4) => (fileFolderMap[getFileKey2(f4)] ?? null) === parentFid);
    }
    const mul = sortDir === "asc" ? 1 : -1;
    return list.sort((a4, b2) => {
      if (sortField === "name") return getDisplayName(a4).localeCompare(getDisplayName(b2), "zh-CN") * mul;
      if (sortField === "size") return (a4.sizeBytes - b2.sizeBytes) * mul;
      return (new Date(a4.updatedAt).getTime() - new Date(b2.updatedAt).getTime()) * mul;
    });
  }, [activeFile, activeDriveFiles, vaultDriveFiles, vaultSet, fileFolderMap, currentLoc, sortField, sortDir, fileAliases]);
  const activeFileIndex = w2(
    () => activeFile ? detailContextFiles.findIndex((f4) => getFileKey2(f4) === getFileKey2(activeFile)) : -1,
    [activeFile, detailContextFiles]
  );
  const prevSiblingFile = activeFileIndex > 0 ? detailContextFiles[activeFileIndex - 1] : null;
  const nextSiblingFile = activeFileIndex >= 0 && activeFileIndex < detailContextFiles.length - 1 ? detailContextFiles[activeFileIndex + 1] : null;
  const siblingFiles = w2(() => {
    if (!activeFile) return [];
    const activeKey = getFileKey2(activeFile);
    return detailContextFiles.filter((f4) => getFileKey2(f4) !== activeKey).slice(0, 6);
  }, [activeFile, detailContextFiles]);
  const switchDetailFile = (target) => {
    if (currentLoc.kind !== "file") return;
    const nextLoc = {
      kind: "file",
      fileKey: getFileKey2(target),
      fromDeviceLabel: currentLoc.fromDeviceLabel,
      fromVault: currentLoc.fromVault
    };
    setNavStack((prev) => {
      const copy = [...prev];
      copy[navIndex] = nextLoc;
      return copy;
    });
  };
  const handleSaveFileTags = (fileKey, nextTags) => {
    const nextMap = { ...fileTags };
    if (nextTags.length === 0) delete nextMap[fileKey];
    else nextMap[fileKey] = nextTags;
    void onUpdateDriveCatalog({ fileTags: nextMap });
  };
  const handleSaveFileNote = (fileKey, nextNote) => {
    const nextMap = { ...fileNotes };
    const clean = nextNote.trim();
    if (!clean) delete nextMap[fileKey];
    else nextMap[fileKey] = clean;
    void onUpdateDriveCatalog({ fileNotes: nextMap });
    onToast("ok", clean ? "\u5DF2\u4FDD\u5B58\u6587\u4EF6\u5907\u6CE8" : "\u5DF2\u6E05\u7A7A\u6587\u4EF6\u5907\u6CE8");
  };
  A2(() => {
    if (currentLoc.kind !== "file") return;
    const onArrowNav = (e3) => {
      const target = e3.target;
      const isEditing = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement || Boolean(target?.isContentEditable);
      if (isEditing || newFolderOpen || renameFolderTarget || renameFileTarget || moveFileKeys || backupModalOpen || cloudAddModalOpen) {
        return;
      }
      if (e3.key === "ArrowLeft" && prevSiblingFile) {
        e3.preventDefault();
        switchDetailFile(prevSiblingFile);
      } else if (e3.key === "ArrowRight" && nextSiblingFile) {
        e3.preventDefault();
        switchDetailFile(nextSiblingFile);
      }
    };
    window.addEventListener("keydown", onArrowNav);
    return () => window.removeEventListener("keydown", onArrowNav);
  }, [
    currentLoc,
    prevSiblingFile,
    nextSiblingFile,
    navIndex,
    newFolderOpen,
    renameFolderTarget,
    renameFileTarget,
    moveFileKeys,
    backupModalOpen,
    cloudAddModalOpen
  ]);
  const usedGb = defaultTargetDevice.storageTotalGb !== void 0 && defaultTargetDevice.storageFreeGb !== void 0 ? Math.max(0, defaultTargetDevice.storageTotalGb - defaultTargetDevice.storageFreeGb) : void 0;
  const usedPct = defaultTargetDevice.storageTotalGb && usedGb !== void 0 ? Math.min(100, Math.round(usedGb / defaultTargetDevice.storageTotalGb * 100)) : 0;
  const currentTargetObj = meshDevices.find((d3) => d3.nodeId === sendTargetDevice) ?? defaultTargetDevice;
  const showBreadcrumbs = currentLoc.kind === "file" || currentLoc.kind === "device" || currentLoc.kind === "folder" && currentLoc.folderId !== null || categoryTab !== "all" || searchQuery.trim().length > 0;
  const categoryLabels = {
    all: "\u5168\u90E8\u6587\u4EF6",
    recent: "\u6700\u8FD1",
    document: "\u6587\u6863",
    image: "\u56FE\u7247",
    video: "\u89C6\u9891",
    archive: "\u538B\u7F29\u5305",
    starred: "\u5FEB\u6377\u8BBF\u95EE",
    local: "\u672C\u673A\u5DF2\u4E0B",
    vault: "\u9690\u85CF\u7A7A\u95F4",
    trash: "\u56DE\u6536\u7AD9"
  };
  return /* @__PURE__ */ a3(
    "section",
    {
      class: `dv-workspace ${isDragOver ? "is-drag-over" : ""}`,
      onDragOver: (e3) => {
        if (dragPayload) return;
        e3.preventDefault();
        setIsDragOver(true);
      },
      onDragLeave: (e3) => {
        if (e3.currentTarget === e3.target) setIsDragOver(false);
      },
      onDrop: (e3) => {
        if (dragPayload) return;
        e3.preventDefault();
        e3.stopPropagation();
        setIsDragOver(false);
        const files = Array.from(e3.dataTransfer?.files ?? []);
        if (files.length === 0) return;
        const paths = files.map((f4) => window.fognasDesktop.getDroppedFilePath(f4)).filter((p3) => Boolean(p3));
        if (paths.length === 0) {
          if (!window.fognasDesktop.onNativeFileDrop) onToast("info", "\u8BF7\u70B9\u51FB\u300C\u4E0A\u4F20\u300D\u6309\u94AE\u9009\u62E9\u672C\u5730\u6587\u4EF6");
          return;
        }
        onDropFiles(paths, currentTargetObj.nodeId, currentTargetObj.name, currentFolderId);
      },
      children: [
        isDragOver && !dragPayload && /* @__PURE__ */ a3("div", { class: "dv-drop-overlay", onDragLeave: () => setIsDragOver(false), children: /* @__PURE__ */ a3("div", { class: "dv-drop-card", children: [
          /* @__PURE__ */ a3("div", { class: "dv-drop-icon", children: "\u2191" }),
          /* @__PURE__ */ a3("div", { class: "dv-drop-title", children: [
            "\u677E\u5F00\u9F20\u6807\uFF0C\u7ACB\u5373\u9AD8\u901F\u4E0A\u4F20\u81F3 ",
            currentTargetObj.name,
            currentFolderId && folderById.get(currentFolderId) ? ` / ${folderById.get(currentFolderId).name}` : ""
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-drop-sub", children: "\u81EA\u52A8\u7ED5\u8FC7\u4EE3\u7406\u591A\u901A\u9053\u5E76\u53D1\u52A0\u901F \xB7 SHA-256 \u5B8C\u6574\u6821\u9A8C\u5E76\u4FDD\u7559\u539F\u6587\u4EF6\u540D" })
        ] }) }),
        /* @__PURE__ */ a3("div", { class: "dv-topbar", children: [
          /* @__PURE__ */ a3("div", { class: "dv-nav-btns", children: [
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "dv-icon-btn",
                disabled: !canGoBack,
                title: "\u540E\u9000",
                "aria-label": "\u540E\u9000",
                onClick: goBack,
                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M15 18l-6-6 6-6", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
              }
            ),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "dv-icon-btn",
                disabled: !canGoForward,
                title: "\u524D\u8FDB",
                "aria-label": "\u524D\u8FDB",
                onClick: goForward,
                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M9 18l6-6-6-6", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
              }
            ),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `dv-icon-btn ${syncing ? "is-spinning" : ""}`,
                title: "\u540C\u6B65\u5237\u65B0\u4E91\u76D8",
                "aria-label": "\u540C\u6B65\u5237\u65B0\u4E91\u76D8",
                onClick: () => void handleRefresh(),
                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
              }
            )
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-search-pill", children: [
            /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
              /* @__PURE__ */ a3("circle", { cx: "11", cy: "11", r: "7" }),
              /* @__PURE__ */ a3("path", { d: "M20 20l-3.6-3.6", "stroke-linecap": "round" })
            ] }),
            /* @__PURE__ */ a3(
              "input",
              {
                class: "dv-search-input",
                placeholder: "\u4E91\u76D8\u6587\u4EF6 + \u8BBE\u5907\u76EE\u5F55\u68C0\u7D22\u2026",
                value: searchQuery,
                onInput: (e3) => {
                  const val = e3.target.value;
                  setSearchQuery(val);
                  if (currentLoc.kind === "file" && val.trim()) {
                    pushLocation({ kind: "folder", folderId: null });
                  }
                }
              }
            ),
            searchQuery && /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "dv-search-clear",
                title: "\u6E05\u7A7A\u641C\u7D22",
                onClick: () => setSearchQuery(""),
                children: "\u2715"
              }
            )
          ] }),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-capacity-pill",
              title: `\u9ED8\u8BA4\u5B58\u50A8\u5E93\uFF1A${defaultTargetDevice.name}\uFF08\u70B9\u51FB\u67E5\u770B\u8BBE\u5907\u4E0E\u5BB9\u91CF\u8BE6\u60C5\uFF09`,
              onClick: () => onNavigateTab("devices"),
              children: [
                /* @__PURE__ */ a3("span", { class: `status-dot ${defaultTargetDevice.online ? "dot-ok" : "dot-idle"}` }),
                /* @__PURE__ */ a3("span", { class: "dv-cap-name", children: defaultTargetDevice.name }),
                defaultTargetDevice.storageTotalGb !== void 0 && usedGb !== void 0 && /* @__PURE__ */ a3($, { children: [
                  /* @__PURE__ */ a3("span", { class: "dv-cap-val", children: [
                    formatCapacityCompact(usedGb),
                    " / ",
                    formatCapacityCompact(defaultTargetDevice.storageTotalGb)
                  ] }),
                  /* @__PURE__ */ a3("span", { class: "dv-cap-bar", children: /* @__PURE__ */ a3("span", { class: "dv-cap-fill", style: { width: `${usedPct}%` } }) })
                ] })
              ]
            }
          )
        ] }),
        isRootOverview && /* @__PURE__ */ a3("div", { class: "dv-shelf", children: [
          /* @__PURE__ */ a3("div", { class: "dv-shelf-col dv-shelf-recent", children: [
            /* @__PURE__ */ a3("div", { class: "dv-shelf-head", children: [
              /* @__PURE__ */ a3("span", { class: "dv-shelf-title", children: "\u6700\u8FD1\u6587\u4EF6" }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-shelf-more",
                  onClick: () => setCategoryTab("recent"),
                  children: "\u67E5\u770B\u66F4\u591A \u203A"
                }
              )
            ] }),
            /* @__PURE__ */ a3("div", { class: "dv-tile-row", children: recentFiles.length === 0 ? /* @__PURE__ */ a3("div", { class: "dv-shelf-empty", children: "\u6682\u65E0\u6700\u8FD1\u6587\u4EF6" }) : recentFiles.map((file) => {
              const key = getFileKey2(file);
              return /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  title: `${file.fileName} (${formatNetdiskSize(file.sizeBytes)})`,
                  onClick: () => pushLocation({ kind: "file", fileKey: key }),
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(file.fileName), size: 42 }) }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: file.fileName })
                  ]
                },
                key
              );
            }) })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-shelf-col dv-shelf-devices", children: [
            /* @__PURE__ */ a3("div", { class: "dv-shelf-head", children: [
              /* @__PURE__ */ a3("span", { class: "dv-shelf-title", children: "\u8BBE\u5907\u4E0E\u5FEB\u6377\u76EE\u5F55" }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-shelf-more",
                  onClick: () => onNavigateTab("devices"),
                  children: "\u67E5\u770B\u66F4\u591A \u203A"
                }
              )
            ] }),
            /* @__PURE__ */ a3("div", { class: "dv-tile-row", children: [
              meshDevices.slice(0, 2).map((dev) => /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  title: dev.kind === "nas" ? `\u6D4F\u89C8 ${dev.name} \u4E2D\u7684\u6587\u4EF6` : `${dev.name} (${dev.lastSeenAt})`,
                  onClick: () => {
                    if (dev.kind === "nas" || dev.isDefaultTarget) {
                      setCategoryTab("all");
                      pushLocation({ kind: "device", deviceLabel: dev.name });
                    } else {
                      onNavigateTab("devices");
                    }
                  },
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: [
                      /* @__PURE__ */ a3(DriveToolTileIcon, { kind: dev.kind === "nas" ? "nas" : "pc" }),
                      dev.isDefaultTarget && /* @__PURE__ */ a3("span", { class: "dv-tile-badge", children: "\u9ED8\u8BA4" })
                    ] }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: dev.name })
                  ]
                },
                dev.nodeId
              )),
              folders.slice(0, 2).map((fld) => /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  title: `\u6253\u5F00\u6587\u4EF6\u5939\u300C${fld.name}\u300D`,
                  onClick: () => {
                    setCategoryTab("all");
                    pushLocation({ kind: "folder", folderId: fld.id });
                  },
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 42 }) }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: fld.name })
                  ]
                },
                fld.id
              ))
            ] })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-shelf-col dv-shelf-tools", children: [
            /* @__PURE__ */ a3("div", { class: "dv-shelf-head", children: [
              /* @__PURE__ */ a3("span", { class: "dv-shelf-title", children: "\u5E38\u7528\u5DE5\u5177" }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-shelf-more",
                  onClick: () => onNavigateTab("transfers"),
                  children: "\u4F20\u8F93\u4E2D\u5FC3 \u203A"
                }
              )
            ] }),
            /* @__PURE__ */ a3("div", { class: "dv-tile-row", children: [
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  onClick: () => setBackupModalOpen(true),
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: [
                      /* @__PURE__ */ a3(DriveToolTileIcon, { kind: "backup" }),
                      backupRules.filter((r3) => r3.enabled).length > 0 && /* @__PURE__ */ a3("span", { class: "dv-tile-badge", children: "\u81EA\u52A8" })
                    ] }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: "\u6587\u4EF6\u5939\u5907\u4EFD" })
                  ]
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  onClick: () => onNavigateTab("devices"),
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: /* @__PURE__ */ a3(DriveToolTileIcon, { kind: "mesh" }) }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: "\u8BBE\u5907\u4E92\u4F20" })
                  ]
                }
              ),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-quick-tile",
                  onClick: () => onNavigateTab("transfers"),
                  children: [
                    /* @__PURE__ */ a3("span", { class: "dv-quick-thumb", children: /* @__PURE__ */ a3(DriveToolTileIcon, { kind: "boost" }) }),
                    /* @__PURE__ */ a3("span", { class: "dv-quick-label", children: "\u591A\u6BB5\u52A0\u901F" })
                  ]
                }
              )
            ] })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dv-tabs-row", children: /* @__PURE__ */ a3("div", { class: "dv-tabs-list", children: [
          [
            ["all", "\u5168\u90E8"],
            ["recent", "\u6700\u8FD1"],
            ["document", "\u6587\u6863"],
            ["image", "\u56FE\u7247"],
            ["video", "\u89C6\u9891"],
            ["archive", "\u538B\u7F29\u5305"]
          ].map(([id, label]) => /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: `dv-tab-btn ${categoryTab === id && currentLoc.kind !== "file" ? "is-active" : ""}`,
              onClick: () => {
                setCategoryTab(id);
                setSelectedIds(/* @__PURE__ */ new Set());
                if (currentLoc.kind !== "folder" || currentLoc.folderId !== null) {
                  pushLocation({ kind: "folder", folderId: null });
                }
              },
              children: label
            },
            id
          )),
          /* @__PURE__ */ a3("span", { class: "dv-tabs-divider", "aria-hidden": "true" }),
          [
            ["starred", "\u5FEB\u6377\u8BBF\u95EE"],
            ["local", "\u672C\u673A\u5DF2\u4E0B"],
            ["vault", "\u9690\u85CF\u7A7A\u95F4"],
            ["trash", "\u56DE\u6536\u7AD9"]
          ].map(([id, label]) => /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: `dv-tab-btn ${categoryTab === id && currentLoc.kind !== "file" ? "is-active" : ""}`,
              onClick: () => {
                setCategoryTab(id);
                setSelectedIds(/* @__PURE__ */ new Set());
                if (currentLoc.kind !== "folder" || currentLoc.folderId !== null) {
                  pushLocation({ kind: "folder", folderId: null });
                }
              },
              children: [
                id === "vault" && /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "13", height: "13", fill: "none", stroke: "currentColor", "stroke-width": "2", children: [
                  /* @__PURE__ */ a3("rect", { x: "5", y: "11", width: "14", height: "10", rx: "2" }),
                  vaultUnlocked ? /* @__PURE__ */ a3("path", { d: "M8 11V7a4 4 0 0 1 7.6-1.6", "stroke-linecap": "round" }) : /* @__PURE__ */ a3("path", { d: "M8 11V7.5a4 4 0 0 1 8 0V11", "stroke-linecap": "round" })
                ] }),
                label,
                id === "starred" && starredKeys.length > 0 && /* @__PURE__ */ a3("span", { class: "dv-tab-count", children: starredKeys.length }),
                id === "trash" && trashedDriveFiles.length > 0 && /* @__PURE__ */ a3("span", { class: "dv-tab-count is-trash-count", children: trashedDriveFiles.length })
              ]
            },
            id
          ))
        ] }) }),
        categoryTab === "trash" && currentLoc.kind !== "file" ? /* @__PURE__ */ a3(
          RecycleBinView,
          {
            files: trashedDriveFiles,
            trashedMap,
            purgedCount: purgedKeys.length,
            folderById,
            getDisplayName,
            onRestore: handleRestoreFromTrash,
            onPurge: handlePurgeFromTrash,
            onRestoreAllPurged: handleRestoreAllPurged
          }
        ) : categoryTab === "vault" && currentLoc.kind !== "file" || currentLoc.kind === "file" && activeFileInVault && !vaultUnlocked ? /* @__PURE__ */ a3(
          PrivateVaultView,
          {
            files: vaultDriveFiles,
            hasPasscode: hasVaultPasscode,
            unlocked: vaultUnlocked,
            dispatchingHash,
            getDisplayName,
            onSetupPasscode: onSetupVaultPasscode,
            onVerifyPasscode: onVerifyVaultPasscode,
            onUnlockSuccess: () => {
              setVaultUnlocked(true);
              if (pendingVaultKeys && pendingVaultKeys.length > 0) {
                const keysToMove = pendingVaultKeys;
                setPendingVaultKeys(null);
                const nextVault = [.../* @__PURE__ */ new Set([...vaultKeys, ...keysToMove])];
                const nextStarred = starredKeys.filter((k2) => !keysToMove.includes(k2));
                void onUpdateDriveCatalog({ vaultKeys: nextVault, starredKeys: nextStarred });
                onToast("ok", `\u5DF2\u5C06 ${keysToMove.length} \u4E2A\u6587\u4EF6\u5B89\u5168\u79FB\u5165\u9690\u85CF\u7A7A\u95F4`);
              }
            },
            onLockNow: () => {
              setVaultUnlocked(false);
              if (currentLoc.kind === "file" && activeFileInVault) {
                pushLocation({ kind: "folder", folderId: null });
              }
              onToast("info", "\u9690\u85CF\u7A7A\u95F4\u5DF2\u9501\u5B9A");
            },
            onOpenFileDetail: (fk) => pushLocation({ kind: "file", fileKey: fk, fromVault: true }),
            onDownloadFile: (file) => onDispatchFile(file, health?.nodeId, "\u672C\u673A"),
            onSendFile: (file) => onOpenDispatchPicker(file),
            onRemoveFromVault: handleRemoveFromVault,
            onMoveToTrash: handleMoveToTrash
          }
        ) : currentLoc.kind === "file" && activeFile ? /* @__PURE__ */ a3("div", { class: "dv-file-detail-stage", children: [
          /* @__PURE__ */ a3("div", { class: "dv-breadcrumb-bar", children: [
            /* @__PURE__ */ a3("div", { class: "dv-breadcrumbs", children: [
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "dv-crumb-link",
                  onClick: () => {
                    setCategoryTab(activeFileInVault || currentLoc.fromVault ? "vault" : "all");
                    pushLocation({ kind: "folder", folderId: null });
                  },
                  children: activeFileInVault || currentLoc.fromVault ? "\u9690\u85CF\u7A7A\u95F4" : "\u5168\u90E8\u6587\u4EF6"
                }
              ),
              currentLoc.fromDeviceLabel && /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-crumb-link",
                    onClick: () => {
                      setCategoryTab("all");
                      pushLocation({ kind: "device", deviceLabel: currentLoc.fromDeviceLabel });
                    },
                    children: currentLoc.fromDeviceLabel
                  }
                )
              ] }),
              folderBreadcrumbs.map((fld) => /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-crumb-link",
                    onClick: () => {
                      setCategoryTab("all");
                      pushLocation({ kind: "folder", folderId: fld.id });
                    },
                    children: fld.name
                  }
                )
              ] }, fld.id)),
              /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3("span", { class: "dv-crumb-current", children: getDisplayName(activeFile) })
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "dv-detail-nav-cluster", children: [
              detailContextFiles.length > 1 && /* @__PURE__ */ a3("div", { class: "dv-detail-stepper", role: "group", "aria-label": "\u540C\u76EE\u5F55\u6587\u4EF6\u5207\u6362", children: [
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-stepper-btn",
                    disabled: !prevSiblingFile,
                    title: prevSiblingFile ? `\u4E0A\u4E00\u4E2A\uFF1A${getDisplayName(prevSiblingFile)} (\u2190)` : "\u5DF2\u662F\u7B2C\u4E00\u4E2A\u6587\u4EF6",
                    onClick: () => prevSiblingFile && switchDetailFile(prevSiblingFile),
                    children: "\u2190 \u4E0A\u4E00\u4E2A"
                  }
                ),
                /* @__PURE__ */ a3("span", { class: "dv-stepper-pos", children: [
                  activeFileIndex >= 0 ? activeFileIndex + 1 : 1,
                  " / ",
                  detailContextFiles.length
                ] }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-stepper-btn",
                    disabled: !nextSiblingFile,
                    title: nextSiblingFile ? `\u4E0B\u4E00\u4E2A\uFF1A${getDisplayName(nextSiblingFile)} (\u2192)` : "\u5DF2\u662F\u6700\u540E\u4E00\u4E2A\u6587\u4EF6",
                    onClick: () => nextSiblingFile && switchDetailFile(nextSiblingFile),
                    children: "\u4E0B\u4E00\u4E2A \u2192"
                  }
                )
              ] }),
              /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: goBack, children: "\u2190 \u8FD4\u56DE\u5217\u8868" })
            ] })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-detail-grid", children: [
            /* @__PURE__ */ a3("div", { class: "dv-detail-main", children: [
              /* @__PURE__ */ a3("div", { class: "dv-detail-hero", children: [
                /* @__PURE__ */ a3("div", { class: "dv-detail-emblem", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(activeFile.fileName), size: 76 }) }),
                /* @__PURE__ */ a3("div", { class: "dv-detail-headline", children: [
                  /* @__PURE__ */ a3("h2", { class: "dv-detail-filename", children: getDisplayName(activeFile) }),
                  /* @__PURE__ */ a3("div", { class: "dv-detail-badges", children: [
                    /* @__PURE__ */ a3("span", { class: "dv-chip-soft", children: describeFileType(activeFile.fileName) }),
                    /* @__PURE__ */ a3("span", { class: "dv-chip-soft", children: formatNetdiskSize(activeFile.sizeBytes) }),
                    /* @__PURE__ */ a3("span", { class: "dv-chip-soft", children: [
                      "\u5B58\u50A8\u4E8E ",
                      activeFile.storedOnLabel
                    ] }),
                    /* @__PURE__ */ a3("span", { class: "mini-badge tone-ok", children: "SHA-256 \u5B8C\u6574\u6027\u5DF2\u6821\u9A8C" })
                  ] })
                ] })
              ] }),
              /* @__PURE__ */ a3(
                FileDetailPreview,
                {
                  file: activeFile,
                  displayName: getDisplayName(activeFile),
                  isMac,
                  dispatchingHash,
                  onDownloadToLocal: () => onDispatchFile(activeFile, health?.nodeId, "\u672C\u673A"),
                  onToast
                }
              ),
              activeFileTransfer && /* @__PURE__ */ a3("div", { class: "dv-detail-live-box", children: [
                /* @__PURE__ */ a3("div", { class: "drive-live-head", children: [
                  /* @__PURE__ */ a3("div", { children: [
                    /* @__PURE__ */ a3("span", { class: "live-tag", children: activeFileTransfer.direction === "upload" ? "\u4E0A\u4F20\u4E2D" : "\u9AD8\u901F\u4E0B\u8F7D\u4E2D" }),
                    /* @__PURE__ */ a3("strong", { children: [
                      activeFileTransfer.speedMbps.toFixed(1),
                      " Mbps"
                    ] }),
                    /* @__PURE__ */ a3("span", { class: "cell-sub", style: { marginLeft: "8px" }, children: [
                      formatBytes(activeFileTransfer.downloadedBytes),
                      " / ",
                      formatBytes(activeFileTransfer.totalBytes),
                      " \xB7 \u5269\u4F59",
                      " ",
                      formatEta(activeFileTransfer.etaSeconds)
                    ] })
                  ] }),
                  /* @__PURE__ */ a3("button", { type: "button", class: "inline-link", onClick: () => onNavigateTab("transfers"), children: "\u67E5\u770B IDM \u5206\u6BB5\u660E\u7EC6 \u2192" })
                ] }),
                /* @__PURE__ */ a3("div", { class: "idm-overall-row", style: { marginTop: "8px" }, children: [
                  /* @__PURE__ */ a3("div", { class: "idm-overall-track", children: /* @__PURE__ */ a3("div", { class: "idm-overall-fill", style: { width: `${activeFileTransfer.progressPct}%` } }) }),
                  /* @__PURE__ */ a3("span", { class: "idm-overall-pct", children: [
                    activeFileTransfer.progressPct.toFixed(1),
                    "%"
                  ] })
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-detail-actions", children: [
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-btn-blue",
                    disabled: dispatchingHash === activeFile.contentHash || activeFile.available === false,
                    onClick: () => onDispatchFile(activeFile, health?.nodeId, "\u672C\u673A"),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M12 4v12m0 0l-4.5-4.5M12 16l4.5-4.5M4 20h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                      dispatchingHash === activeFile.contentHash ? "\u4E0B\u53D1\u4F20\u8F93\u4E2D\u2026" : "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A"
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    disabled: activeFile.available === false,
                    onClick: () => onOpenDispatchPicker(activeFile),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                        /* @__PURE__ */ a3("circle", { cx: "18", cy: "5", r: "3" }),
                        /* @__PURE__ */ a3("circle", { cx: "6", cy: "12", r: "3" }),
                        /* @__PURE__ */ a3("circle", { cx: "18", cy: "19", r: "3" }),
                        /* @__PURE__ */ a3("path", { d: "M8.6 13.5l6.8 4M15.4 6.5l-6.8 4" })
                      ] }),
                      "\u53D1\u7ED9\u4E92\u8054\u8BBE\u5907"
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: `dv-pill-outline ${starredSet.has(getFileKey2(activeFile)) ? "is-starred" : ""}`,
                    onClick: () => toggleStar(getFileKey2(activeFile), activeFile.fileName),
                    children: starredSet.has(getFileKey2(activeFile)) ? "\u2605 \u5DF2\u52A0\u5165\u5FEB\u6377\u8BBF\u95EE" : "\u2606 \u5FEB\u6377\u8BBF\u95EE"
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => {
                      const key = getFileKey2(activeFile);
                      setMoveFileKeys([key]);
                      setMoveDestFolderId(fileFolderMap[key] || "__root__");
                    },
                    children: "\u79FB\u52A8\u5230\u6587\u4EF6\u5939"
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => {
                      setRenameFileTarget(activeFile);
                      setRenameFileValue(getDisplayName(activeFile));
                    },
                    children: "\u91CD\u547D\u540D\u663E\u793A\u540D"
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => {
                      const key = getFileKey2(activeFile);
                      if (activeFileInVault) handleRemoveFromVault([key]);
                      else handleMoveToVault([key]);
                    },
                    children: activeFileInVault ? "\u79FB\u51FA\u9690\u85CF\u7A7A\u95F4" : "\u79FB\u5165\u9690\u85CF\u7A7A\u95F4"
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline is-danger",
                    onClick: () => handleMoveToTrash([getFileKey2(activeFile)]),
                    children: "\u79FB\u5165\u56DE\u6536\u7AD9"
                  }
                ),
                activeFileHistory?.savedPath && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => void window.fognasDesktop.revealPath(activeFileHistory.savedPath),
                    children: isMac ? "\u5728 Finder \u4E2D\u663E\u793A" : "\u6253\u5F00\u672C\u673A\u4F4D\u7F6E"
                  }
                )
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-detail-section", children: [
                /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", children: "\u672C\u673A\u4F20\u8F93\u4E0E\u6821\u9A8C\u6458\u8981" }),
                activeFileHistory ? /* @__PURE__ */ a3("div", { class: "dv-detail-kv-grid", children: [
                  /* @__PURE__ */ a3("div", { class: "dv-kv-box", children: [
                    /* @__PURE__ */ a3("span", { class: "dv-kv-label", children: "\u6700\u8FD1\u65B9\u5411" }),
                    /* @__PURE__ */ a3("strong", { class: "dv-kv-val", children: activeFileHistory.direction === "upload" ? "\u2191 \u4E0A\u4F20\u5B58\u5165" : "\u2193 \u591A\u6BB5\u62C9\u56DE" })
                  ] }),
                  /* @__PURE__ */ a3("div", { class: "dv-kv-box", children: [
                    /* @__PURE__ */ a3("span", { class: "dv-kv-label", children: "\u5E73\u5747\u4F20\u8F93\u901F\u7387" }),
                    /* @__PURE__ */ a3("strong", { class: "dv-kv-val", children: [
                      activeFileHistory.avgMbps.toFixed(2),
                      " Mbps"
                    ] })
                  ] }),
                  /* @__PURE__ */ a3("div", { class: "dv-kv-box", children: [
                    /* @__PURE__ */ a3("span", { class: "dv-kv-label", children: "\u5B8C\u6210\u8017\u65F6" }),
                    /* @__PURE__ */ a3("strong", { class: "dv-kv-val", children: [
                      (activeFileHistory.durationMs / 1e3).toFixed(1),
                      " \u79D2"
                    ] })
                  ] }),
                  /* @__PURE__ */ a3("div", { class: "dv-kv-box", children: [
                    /* @__PURE__ */ a3("span", { class: "dv-kv-label", children: "\u5E76\u53D1\u901A\u9053\u6570" }),
                    /* @__PURE__ */ a3("strong", { class: "dv-kv-val", children: [
                      Object.keys(activeFileHistory.providersUsed || {}).length || 1,
                      " \u8DEF"
                    ] })
                  ] })
                ] }) : /* @__PURE__ */ a3("div", { class: "dv-detail-muted", children: [
                  "\u6B64\u6587\u4EF6\u5F53\u524D\u5B58\u653E\u5728 ",
                  /* @__PURE__ */ a3("strong", { children: activeFile.storedOnLabel }),
                  "\uFF0C\u70B9\u51FB\u4E0A\u65B9\u300C\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A\u300D\u5373\u53EF\u81EA\u52A8\u542F\u7528\u591A\u8282\u70B9\u5E76\u53D1\u5F15\u64CE\u62C9\u56DE\u5F53\u524D\u8BBE\u5907\u3002"
                ] })
              ] }),
              siblingFiles.length > 0 && /* @__PURE__ */ a3("div", { class: "dv-detail-section", children: [
                /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", children: "\u540C\u76EE\u5F55\u5176\u4ED6\u6587\u4EF6" }),
                /* @__PURE__ */ a3("div", { class: "dv-sibling-list", children: siblingFiles.map((sib) => {
                  const skey = getFileKey2(sib);
                  return /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-sibling-item",
                      onClick: () => switchDetailFile(sib),
                      children: [
                        /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(sib.fileName), size: 26 }),
                        /* @__PURE__ */ a3("span", { class: "dv-sibling-name", children: getDisplayName(sib) }),
                        /* @__PURE__ */ a3("span", { class: "dv-sibling-size", children: formatNetdiskSize(sib.sizeBytes) })
                      ]
                    },
                    skey
                  );
                }) })
              ] })
            ] }),
            /* @__PURE__ */ a3("aside", { class: "dv-detail-side", children: [
              /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", children: "\u6587\u4EF6\u5C5E\u6027" }),
              /* @__PURE__ */ a3("div", { class: "dv-meta-rows", children: [
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u6587\u4EF6\u7C7B\u578B" }),
                  /* @__PURE__ */ a3("strong", { children: describeFileType(activeFile.fileName) })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u6587\u4EF6\u5927\u5C0F" }),
                  /* @__PURE__ */ a3("strong", { children: formatNetdiskSize(activeFile.sizeBytes) })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u4FEE\u6539\u65F6\u95F4" }),
                  /* @__PURE__ */ a3("strong", { children: formatDotDate2(activeFile.updatedAt) })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u5B58\u653E\u4F4D\u7F6E" }),
                  /* @__PURE__ */ a3("strong", { children: activeFile.storedOnLabel })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u6240\u5728\u76EE\u5F55" }),
                  /* @__PURE__ */ a3("strong", { children: currentLoc.fromDeviceLabel ? currentLoc.fromDeviceLabel : folderBreadcrumbs.length > 0 ? folderBreadcrumbs.map((f4) => f4.name).join(" / ") : "\u5168\u90E8\u6587\u4EF6" })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-meta-row", children: [
                  /* @__PURE__ */ a3("span", { children: "\u53EF\u7528\u72B6\u6001" }),
                  /* @__PURE__ */ a3("strong", { style: { color: activeFile.available === false ? "var(--st-warn)" : "var(--st-ok)" }, children: activeFile.available === false ? "\u5F85\u540C\u6B65" : "\u53EF\u968F\u65F6\u9AD8\u901F\u62C9\u53D6" })
                ] })
              ] }),
              /* @__PURE__ */ a3(
                FileTagsNotesCard,
                {
                  fileKey: activeFileKey,
                  tags: fileTags[activeFileKey] ?? [],
                  note: fileNotes[activeFileKey] ?? "",
                  onSaveTags: (nextTags) => handleSaveFileTags(activeFileKey, nextTags),
                  onSaveNote: (nextNote) => handleSaveFileNote(activeFileKey, nextNote)
                }
              ),
              /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", style: { marginTop: "16px" }, children: "\u5185\u5BB9\u6821\u9A8C\u6307\u7EB9 (SHA-256)" }),
              /* @__PURE__ */ a3("div", { class: "dv-hash-card", children: [
                /* @__PURE__ */ a3("code", { class: "dv-hash-code", children: activeFile.contentHash || "--" }),
                activeFile.contentHash && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "btn-ghost-xs",
                    onClick: () => handleCopyHash(activeFile.contentHash),
                    children: "\u590D\u5236\u6307\u7EB9"
                  }
                )
              ] }),
              activeFileHistory?.savedPath && /* @__PURE__ */ a3($, { children: [
                /* @__PURE__ */ a3("div", { class: "dv-detail-sec-title", style: { marginTop: "16px" }, children: "\u672C\u673A\u5173\u8054\u8DEF\u5F84" }),
                /* @__PURE__ */ a3("div", { class: "dv-hash-card", children: /* @__PURE__ */ a3("code", { class: "dv-hash-code", children: activeFileHistory.savedPath }) })
              ] })
            ] })
          ] })
        ] }) : (
          /* ==================== FOLDER & FILE BROWSER VIEW (IMAGE 1 & IMAGE 2) ==================== */
          /* @__PURE__ */ a3($, { children: [
            /* @__PURE__ */ a3("div", { class: "dv-action-bar", children: [
              selectedIds.size > 0 ? /* @__PURE__ */ a3("div", { class: "dv-action-left", children: [
                /* @__PURE__ */ a3("span", { class: "dv-sel-badge", children: [
                  "\u5DF2\u9009\u62E9 ",
                  selectedIds.size,
                  " \u9879"
                ] }),
                selectedAllDispatchFiles.length > 0 && /* @__PURE__ */ a3($, { children: [
                  /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: () => void handleBatchDownload(), children: [
                    "\u9AD8\u901F\u4E0B\u8F7D (",
                    selectedAllDispatchFiles.length,
                    ")"
                  ] }),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      onClick: () => onOpenBatchDispatchPicker(
                        selectedIds.size === 1 && selectedFolderObjects.length === 1 ? `\u6587\u4EF6\u5939\u300C${selectedFolderObjects[0].name}\u300D` : `\u5DF2\u9009 ${selectedIds.size} \u9879`,
                        selectedAllDispatchFiles
                      ),
                      children: [
                        "\u53D1\u7ED9\u8BBE\u5907 (",
                        selectedAllDispatchFiles.length,
                        ")"
                      ]
                    }
                  )
                ] }),
                selectedFiles.length > 0 && /* @__PURE__ */ a3($, { children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      onClick: () => {
                        setMoveFileKeys(selectedFiles.map((f4) => getFileKey2(f4)));
                        setMoveDestFolderId(currentFolderId || "__root__");
                      },
                      children: "\u79FB\u52A8\u5230\u6587\u4EF6\u5939"
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline",
                      onClick: () => handleMoveToVault(selectedFiles.map((f4) => getFileKey2(f4))),
                      children: "\u79FB\u5165\u9690\u85CF\u7A7A\u95F4"
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-pill-outline is-danger",
                      onClick: () => handleMoveToTrash(selectedFiles.map((f4) => getFileKey2(f4))),
                      children: [
                        "\u79FB\u5165\u56DE\u6536\u7AD9 (",
                        selectedFiles.length,
                        ")"
                      ]
                    }
                  )
                ] }),
                selectedIds.size === 1 && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => {
                      if (selectedFolderObjects.length === 1) {
                        setRenameFolderTarget(selectedFolderObjects[0]);
                        setRenameFolderValue(selectedFolderObjects[0].name);
                      } else if (selectedFiles.length === 1) {
                        setRenameFileTarget(selectedFiles[0]);
                        setRenameFileValue(getDisplayName(selectedFiles[0]));
                      }
                    },
                    children: "\u91CD\u547D\u540D (F2)"
                  }
                ),
                selectedFolderObjects.length > 0 && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline is-danger",
                    onClick: () => {
                      for (const fld of selectedFolderObjects) handleDeleteFolder(fld);
                    },
                    children: [
                      "\u79FB\u9664\u6587\u4EF6\u5939 (",
                      selectedFolderObjects.length,
                      ")"
                    ]
                  }
                ),
                /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setSelectedIds(/* @__PURE__ */ new Set()), children: "\u53D6\u6D88\u9009\u62E9" })
              ] }) : /* @__PURE__ */ a3("div", { class: "dv-action-left", children: [
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-btn-blue",
                    onClick: () => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "files", currentFolderId),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "2.1", children: /* @__PURE__ */ a3("path", { d: "M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                      "\u4E0A\u4F20"
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => {
                      setNewFolderParentId(currentLoc.kind === "folder" ? currentLoc.folderId : null);
                      setNewFolderName("");
                      setNewFolderOpen(true);
                    },
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                        /* @__PURE__ */ a3("path", { d: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" }),
                        /* @__PURE__ */ a3("path", { d: "M12 11v5m-2.5-2.5h5", "stroke-linecap": "round" })
                      ] }),
                      "\u65B0\u5EFA\u6587\u4EF6\u5939"
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "folder", currentFolderId),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M4 17v1a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-1M12 14V6m0 0l-3.5 3.5M12 6l3.5 3.5", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                      "\u4E0A\u4F20\u6587\u4EF6\u5939"
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => setBackupModalOpen(true),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M21 12a9 9 0 0 1-15.4 6.36L3 16M3 12a9 9 0 0 1 15.4-6.36L21 8", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                      "\u81EA\u52A8\u5907\u4EFD",
                      backupRules.length > 0 && /* @__PURE__ */ a3("span", { class: "dv-tab-count", children: backupRules.length })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    onClick: () => setCloudAddModalOpen(true),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                        /* @__PURE__ */ a3("path", { d: "M18 10h-1.26A6 6 0 1 0 7 16h11a4 4 0 0 0 0-8z", "stroke-linecap": "round", "stroke-linejoin": "round" }),
                        /* @__PURE__ */ a3("path", { d: "M12 11v5m-2.5-2.5h5", "stroke-linecap": "round" })
                      ] }),
                      "\u4E91\u6DFB\u52A0",
                      activeCloudAddCount > 0 && /* @__PURE__ */ a3("span", { class: "dv-tab-count", children: activeCloudAddCount })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-pill-outline",
                    disabled: organizing,
                    title: "\u81EA\u52A8\u6309\u6765\u6E90\u76EE\u5F55\u4E0E\u6587\u4EF6\u7C7B\u578B\u6574\u7406\u96F6\u6563\u6587\u4EF6\u5230\u6587\u4EF6\u5939",
                    onClick: () => void handleOrganizeClick(),
                    children: [
                      /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M4 6h16M4 12h10M4 18h6M16 15l2 2 4-4", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                      organizing ? "\u6574\u7406\u4E2D\u2026" : "\u4E00\u952E\u6574\u7406"
                    ]
                  }
                ),
                /* @__PURE__ */ a3("div", { class: "dv-target-select-wrap", title: "\u4E0A\u4F20\u6587\u4EF6\u7684\u9ED8\u8BA4\u5B58\u5165\u8BBE\u5907", children: [
                  /* @__PURE__ */ a3("span", { class: "dv-target-prefix", children: "\u5B58\u5165" }),
                  /* @__PURE__ */ a3(
                    "select",
                    {
                      class: "dv-target-select",
                      "aria-label": "\u5B58\u5165\u76EE\u6807\u8BBE\u5907",
                      value: sendTargetDevice,
                      onChange: (e3) => onChangeSendTarget(e3.target.value),
                      children: meshDevices.map((d3) => /* @__PURE__ */ a3("option", { value: d3.nodeId, children: [
                        d3.name,
                        d3.isDefaultTarget ? "\uFF08\u9ED8\u8BA4\uFF09" : ""
                      ] }, d3.nodeId))
                    }
                  )
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dv-action-right", children: [
                /* @__PURE__ */ a3("div", { class: "dv-popover-anchor", onClick: (e3) => e3.stopPropagation(), children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: `dv-tool-icon-btn ${sortMenuOpen ? "is-active" : ""}`,
                      title: "\u6392\u5E8F\u65B9\u5F0F",
                      "aria-label": "\u6392\u5E8F\u65B9\u5F0F",
                      onClick: () => setSortMenuOpen((v3) => !v3),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M4 7h10M4 12h7M4 17h4M17 6v12m0 0l-3-3m3 3l3-3", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                    }
                  ),
                  sortMenuOpen && /* @__PURE__ */ a3("div", { class: "dv-dropdown-menu", children: [
                    /* @__PURE__ */ a3("div", { class: "dv-dropdown-title", children: "\u6392\u5E8F\u65B9\u5F0F" }),
                    [
                      ["updatedAt", "\u4FEE\u6539\u65F6\u95F4"],
                      ["name", "\u6587\u4EF6\u540D"],
                      ["size", "\u6587\u4EF6\u5927\u5C0F"]
                    ].map(([field, label]) => /* @__PURE__ */ a3(
                      "button",
                      {
                        type: "button",
                        class: `dv-dropdown-item ${sortField === field ? "is-active" : ""}`,
                        onClick: () => {
                          handleSortHeaderClick(field);
                          setSortMenuOpen(false);
                        },
                        children: [
                          /* @__PURE__ */ a3("span", { children: label }),
                          sortField === field && /* @__PURE__ */ a3("span", { children: sortDir === "desc" ? "\u2193" : "\u2191" })
                        ]
                      },
                      field
                    ))
                  ] })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-view-switch", role: "group", "aria-label": "\u89C6\u56FE\u5207\u6362", children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: `dv-view-btn ${viewMode === "list" ? "is-active" : ""}`,
                      title: "\u5217\u8868\u89C6\u56FE",
                      "aria-label": "\u5217\u8868\u89C6\u56FE",
                      onClick: () => handleSetViewMode("list"),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01", "stroke-linecap": "round" }) })
                    }
                  ),
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: `dv-view-btn ${viewMode === "grid" ? "is-active" : ""}`,
                      title: "\u7F51\u683C\u89C6\u56FE",
                      "aria-label": "\u7F51\u683C\u89C6\u56FE",
                      onClick: () => handleSetViewMode("grid"),
                      children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                        /* @__PURE__ */ a3("rect", { x: "4", y: "4", width: "6.5", height: "6.5", rx: "1.2" }),
                        /* @__PURE__ */ a3("rect", { x: "13.5", y: "4", width: "6.5", height: "6.5", rx: "1.2" }),
                        /* @__PURE__ */ a3("rect", { x: "4", y: "13.5", width: "6.5", height: "6.5", rx: "1.2" }),
                        /* @__PURE__ */ a3("rect", { x: "13.5", y: "13.5", width: "6.5", height: "6.5", rx: "1.2" })
                      ] })
                    }
                  )
                ] }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: `dv-tool-icon-btn ${syncing ? "is-spinning" : ""}`,
                    title: "\u5237\u65B0\u5217\u8868",
                    "aria-label": "\u5237\u65B0\u5217\u8868",
                    onClick: () => void handleRefresh(),
                    children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                  }
                )
              ] })
            ] }),
            showBreadcrumbs && /* @__PURE__ */ a3("div", { class: "dv-breadcrumb-bar", children: /* @__PURE__ */ a3("div", { class: "dv-breadcrumbs", children: [
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: `dv-crumb-link ${dropTargetId === "__root__" ? "is-drop-target" : ""}`,
                  onDragOver: (e3) => {
                    if (!dragPayload) return;
                    e3.preventDefault();
                    e3.stopPropagation();
                    setDropTargetId("__root__");
                  },
                  onDragLeave: () => {
                    if (dropTargetId === "__root__") setDropTargetId(null);
                  },
                  onDrop: (e3) => handleDropIntoFolder(e3, null),
                  onClick: () => {
                    setSearchQuery("");
                    setCategoryTab("all");
                    pushLocation({ kind: "folder", folderId: null });
                  },
                  children: "\u5168\u90E8\u6587\u4EF6"
                }
              ),
              currentLoc.kind === "device" && /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3("span", { class: "dv-crumb-current", children: currentLoc.deviceLabel })
              ] }),
              currentLoc.kind === "folder" && folderBreadcrumbs.map((fld, idx) => {
                const isLast = idx === folderBreadcrumbs.length - 1 && categoryTab === "all" && !searchQuery.trim();
                return /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                  /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                  isLast ? /* @__PURE__ */ a3("span", { class: "dv-crumb-current", children: fld.name }) : /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: `dv-crumb-link ${dropTargetId === fld.id ? "is-drop-target" : ""}`,
                      onDragOver: (e3) => {
                        if (!dragPayload) return;
                        e3.preventDefault();
                        e3.stopPropagation();
                        setDropTargetId(fld.id);
                      },
                      onDragLeave: () => {
                        if (dropTargetId === fld.id) setDropTargetId(null);
                      },
                      onDrop: (e3) => handleDropIntoFolder(e3, fld.id),
                      onClick: () => pushLocation({ kind: "folder", folderId: fld.id }),
                      children: fld.name
                    }
                  )
                ] }, fld.id);
              }),
              categoryTab !== "all" && /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3("span", { class: "dv-crumb-current", children: categoryLabels[categoryTab] })
              ] }),
              searchQuery.trim() && /* @__PURE__ */ a3("span", { class: "dv-crumb-seg", children: [
                /* @__PURE__ */ a3("span", { class: "dv-crumb-sep", children: "/" }),
                /* @__PURE__ */ a3("span", { class: "dv-crumb-current", children: [
                  "\u641C\u7D22\u201C",
                  searchQuery.trim(),
                  "\u201D"
                ] })
              ] })
            ] }) }),
            activeTransfers.length > 0 && /* @__PURE__ */ a3("div", { class: "dv-live-strip", onClick: () => onNavigateTab("transfers"), children: [
              /* @__PURE__ */ a3("div", { class: "dv-live-strip-left", children: [
                /* @__PURE__ */ a3("span", { class: "live-tag", children: activeTransfers[0].status === "fetching_url" ? "\u4E91\u6DFB\u52A0\u62C9\u53D6\u4E2D" : activeTransfers[0].direction === "upload" ? "\u4E0A\u4F20\u52A0\u901F\u4E2D" : "\u4E0B\u8F7D\u52A0\u901F\u4E2D" }),
                /* @__PURE__ */ a3("strong", { class: "dv-live-strip-name", children: activeTransfers[0].fileName }),
                /* @__PURE__ */ a3("span", { class: "cell-sub", children: [
                  activeTransfers[0].speedMbps.toFixed(1),
                  " Mbps \xB7 ",
                  activeTransfers[0].progressPct.toFixed(1),
                  "% \xB7 \u5269\u4F59",
                  " ",
                  formatEta(activeTransfers[0].etaSeconds)
                ] })
              ] }),
              /* @__PURE__ */ a3("span", { class: "inline-link", children: "\u67E5\u770B\u961F\u5217 \u2192" })
            ] }),
            viewMode === "list" ? /* @__PURE__ */ a3("div", { class: "dv-list-wrap", children: [
              /* @__PURE__ */ a3("div", { class: "dv-table-head", children: [
                /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
                  /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3(
                    "input",
                    {
                      type: "checkbox",
                      checked: allChecked,
                      onChange: toggleSelectAll,
                      "aria-label": "\u5168\u9009"
                    }
                  ) }),
                  /* @__PURE__ */ a3("button", { type: "button", class: "dv-th-btn", onClick: () => handleSortHeaderClick("name"), children: [
                    "\u6587\u4EF6\u540D ",
                    sortField === "name" ? sortDir === "desc" ? "\u2193" : "\u2191" : ""
                  ] }),
                  /* @__PURE__ */ a3("span", { class: "dv-loaded-count", children: [
                    "\u5DF2\u5168\u90E8\u52A0\u8F7D\uFF0C\u5171 ",
                    totalVisibleCount,
                    " \u4E2A"
                  ] })
                ] }),
                /* @__PURE__ */ a3("div", { class: "dv-col-size", children: /* @__PURE__ */ a3("button", { type: "button", class: "dv-th-btn", onClick: () => handleSortHeaderClick("size"), children: [
                  "\u5927\u5C0F ",
                  sortField === "size" ? sortDir === "desc" ? "\u2193" : "\u2191" : ""
                ] }) }),
                /* @__PURE__ */ a3("div", { class: "dv-col-type", children: "\u7C7B\u578B" }),
                /* @__PURE__ */ a3("div", { class: "dv-col-time", children: /* @__PURE__ */ a3("button", { type: "button", class: "dv-th-btn", onClick: () => handleSortHeaderClick("updatedAt"), children: [
                  "\u4FEE\u6539\u65F6\u95F4 ",
                  sortField === "updatedAt" ? sortDir === "desc" ? "\u2193" : "\u2191" : ""
                ] }) })
              ] }),
              totalVisibleCount === 0 ? /* @__PURE__ */ a3("div", { class: "dv-empty-state", children: [
                /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 52 }),
                /* @__PURE__ */ a3("div", { class: "dv-empty-title", children: searchQuery.trim() ? `\u672A\u627E\u5230\u5305\u542B\u300C${searchQuery.trim()}\u300D\u7684\u6587\u4EF6` : categoryTab === "starred" ? "\u8FD8\u6CA1\u6709\u5FEB\u6377\u8BBF\u95EE\u6587\u4EF6\uFF0C\u60AC\u505C\u4EFB\u610F\u6587\u4EF6\u70B9\u661F\u6807\u5373\u53EF\u52A0\u5165" : "\u5F53\u524D\u76EE\u5F55\u4E3A\u7A7A" }),
                /* @__PURE__ */ a3("div", { class: "dv-empty-sub", children: [
                  "\u652F\u6301\u62D6\u62FD\u672C\u5730\u6587\u4EF6\u5230\u7A97\u53E3\u4EFB\u610F\u4F4D\u7F6E\uFF0C\u81EA\u52A8\u9AD8\u901F\u5B58\u5165 ",
                  currentTargetObj.name
                ] }),
                /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", marginTop: "6px" }, children: [
                  /* @__PURE__ */ a3(
                    "button",
                    {
                      type: "button",
                      class: "dv-btn-blue",
                      onClick: () => onQuickUpload(currentTargetObj.nodeId, currentTargetObj.name, "files", currentFolderId),
                      children: "\u4E0A\u4F20\u6587\u4EF6"
                    }
                  ),
                  currentFolderId && /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: goBack, children: "\u8FD4\u56DE\u4E0A\u4E00\u7EA7" })
                ] })
              ] }) : /* @__PURE__ */ a3("div", { class: "dv-table-body", children: [
                visibleFolders.map((folder) => {
                  const rowId = `folder:${folder.id}`;
                  const checked = selectedIds.has(rowId);
                  const fstat = folderStatsById.get(folder.id);
                  const itemCount = fstat?.count ?? 0;
                  const isDropHere = dropTargetId === folder.id;
                  return /* @__PURE__ */ a3(
                    "div",
                    {
                      class: `dv-row ${checked ? "is-selected" : ""} ${isDropHere ? "is-drop-target" : ""}`,
                      draggable: true,
                      onDragStart: (e3) => startDragFolder(e3, folder.id),
                      onDragEnd: endInternalDrag,
                      onDragOver: (e3) => {
                        if (!dragPayload) return;
                        if (dragPayload.folderIds.some((fid) => isFolderDescendant(folder.id, fid))) return;
                        e3.preventDefault();
                        e3.stopPropagation();
                        setDropTargetId(folder.id);
                      },
                      onDragLeave: () => {
                        if (dropTargetId === folder.id) setDropTargetId(null);
                      },
                      onDrop: (e3) => handleDropIntoFolder(e3, folder.id),
                      onContextMenu: (e3) => openContextMenu(e3, { kind: "folder", folder }),
                      onClick: () => pushLocation({ kind: "folder", folderId: folder.id }),
                      children: [
                        /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
                          /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3(
                            "input",
                            {
                              type: "checkbox",
                              checked,
                              onChange: () => toggleSelectOne(rowId),
                              "aria-label": `\u9009\u62E9 ${folder.name}`
                            }
                          ) }),
                          /* @__PURE__ */ a3("span", { class: "dv-row-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 32 }) }),
                          /* @__PURE__ */ a3("span", { class: "dv-row-name-text", title: folder.name, children: folder.name }),
                          isDropHere ? /* @__PURE__ */ a3("span", { class: "dv-drop-hint-chip", children: "\u677E\u5F00\u79FB\u5165\u6B64\u76EE\u5F55" }) : itemCount > 0 && /* @__PURE__ */ a3("span", { class: "dv-folder-count-chip", children: [
                            itemCount,
                            " \u9879"
                          ] }),
                          /* @__PURE__ */ a3("div", { class: "dv-row-hover-actions", onClick: (e3) => e3.stopPropagation(), children: [
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn",
                                title: "\u6574\u76EE\u5F55\u4E92\u4F20\u7ED9\u8BBE\u5907",
                                disabled: itemCount === 0,
                                onClick: () => handleSendFolder(folder),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                                  /* @__PURE__ */ a3("circle", { cx: "18", cy: "5", r: "2.7" }),
                                  /* @__PURE__ */ a3("circle", { cx: "6", cy: "12", r: "2.7" }),
                                  /* @__PURE__ */ a3("circle", { cx: "18", cy: "19", r: "2.7" }),
                                  /* @__PURE__ */ a3("path", { d: "M8.5 13.4l7 4.2M15.5 6.4l-7 4.2" })
                                ] })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn",
                                title: "\u9AD8\u901F\u4E0B\u8F7D\u6574\u4E2A\u6587\u4EF6\u5939",
                                disabled: itemCount === 0,
                                onClick: () => handleDownloadFolder(folder),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M12 4v11m0 0l-4-4m4 4l4-4M5 19h14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn",
                                title: "\u91CD\u547D\u540D\u6587\u4EF6\u5939 (F2)",
                                onClick: () => {
                                  setRenameFolderTarget(folder);
                                  setRenameFolderValue(folder.name);
                                },
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn is-danger",
                                title: "\u79FB\u9664\u865A\u62DF\u6587\u4EF6\u5939\uFF08\u4FDD\u7559\u6587\u4EF6\uFF09",
                                onClick: () => handleDeleteFolder(folder),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                              }
                            )
                          ] })
                        ] }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-size dv-muted-cell", children: fstat && fstat.totalBytes > 0 ? formatNetdiskSize(fstat.totalBytes) : "-" }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-type dv-muted-cell", children: "\u6587\u4EF6\u5939" }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-time dv-muted-cell", children: formatDotDate2(fstat?.latestAt || folder.createdAt) })
                      ]
                    },
                    rowId
                  );
                }),
                visibleFiles.map((file) => {
                  const fileKey = getFileKey2(file);
                  const displayName = getDisplayName(file);
                  const rowId = `file:${fileKey}`;
                  const checked = selectedIds.has(rowId);
                  const isStarred = starredSet.has(fileKey);
                  const matchedHist = file.contentHash ? historyByHash.get(file.contentHash) : void 0;
                  const menuOpen = openRowMenuId === rowId;
                  return /* @__PURE__ */ a3(
                    "div",
                    {
                      class: `dv-row ${checked ? "is-selected" : ""} ${menuOpen ? "is-menu-open" : ""}`,
                      draggable: true,
                      onDragStart: (e3) => startDragFile(e3, fileKey),
                      onDragEnd: endInternalDrag,
                      onContextMenu: (e3) => openContextMenu(e3, { kind: "file", file }),
                      onClick: () => pushLocation({
                        kind: "file",
                        fileKey,
                        fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : void 0
                      }),
                      children: [
                        /* @__PURE__ */ a3("div", { class: "dv-col-name", children: [
                          /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3(
                            "input",
                            {
                              type: "checkbox",
                              checked,
                              onChange: () => toggleSelectOne(rowId),
                              "aria-label": `\u9009\u62E9 ${displayName}`
                            }
                          ) }),
                          /* @__PURE__ */ a3("span", { class: "dv-row-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(file.fileName), size: 32 }) }),
                          /* @__PURE__ */ a3("span", { class: "dv-row-name-text", title: displayName, children: displayName }),
                          isStarred && /* @__PURE__ */ a3("span", { class: "dv-star-indicator", title: "\u5DF2\u52A0\u5165\u5FEB\u6377\u8BBF\u95EE", children: "\u2605" }),
                          (fileTags[fileKey] ?? []).slice(0, 2).map((tag) => /* @__PURE__ */ a3("span", { class: "dv-row-tag-chip", title: `\u6807\u7B7E\uFF1A#${tag}`, children: [
                            "#",
                            tag
                          ] }, tag)),
                          /* @__PURE__ */ a3("div", { class: "dv-row-hover-actions", onClick: (e3) => e3.stopPropagation(), children: [
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn",
                                title: "\u4E92\u4F20\u7ED9\u4E92\u8054\u8BBE\u5907",
                                disabled: file.available === false,
                                onClick: () => onOpenDispatchPicker(file),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                                  /* @__PURE__ */ a3("circle", { cx: "18", cy: "5", r: "2.7" }),
                                  /* @__PURE__ */ a3("circle", { cx: "6", cy: "12", r: "2.7" }),
                                  /* @__PURE__ */ a3("circle", { cx: "18", cy: "19", r: "2.7" }),
                                  /* @__PURE__ */ a3("path", { d: "M8.5 13.4l7 4.2M15.5 6.4l-7 4.2" })
                                ] })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn",
                                title: "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A",
                                disabled: dispatchingHash === file.contentHash || file.available === false,
                                onClick: () => onDispatchFile(file, health?.nodeId, "\u672C\u673A"),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M12 4v11m0 0l-4-4m4 4l4-4M5 19h14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: `dv-hover-act-btn ${isStarred ? "is-starred" : ""}`,
                                title: isStarred ? "\u53D6\u6D88\u5FEB\u6377\u8BBF\u95EE" : "\u52A0\u5165\u5FEB\u6377\u8BBF\u95EE",
                                onClick: () => toggleStar(fileKey, displayName),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: isStarred ? "currentColor" : "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M12 3l2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3 6.4 20.2l1.1-6.2L3 9.6l6.2-.9L12 3z", "stroke-linejoin": "round" }) })
                              }
                            ),
                            /* @__PURE__ */ a3(
                              "button",
                              {
                                type: "button",
                                class: "dv-hover-act-btn is-danger",
                                title: "\u79FB\u5165\u56DE\u6536\u7AD9 (Del)",
                                onClick: () => handleMoveToTrash([fileKey]),
                                children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M3 6h18M8 6V4h8v2m-9 0l1 14h8l1-14", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
                              }
                            ),
                            /* @__PURE__ */ a3("div", { class: "dv-popover-anchor", children: [
                              /* @__PURE__ */ a3(
                                "button",
                                {
                                  type: "button",
                                  class: "dv-hover-act-btn",
                                  title: "\u66F4\u591A\u64CD\u4F5C",
                                  onClick: () => setOpenRowMenuId(menuOpen ? null : rowId),
                                  children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "currentColor", children: [
                                    /* @__PURE__ */ a3("circle", { cx: "5", cy: "12", r: "1.7" }),
                                    /* @__PURE__ */ a3("circle", { cx: "12", cy: "12", r: "1.7" }),
                                    /* @__PURE__ */ a3("circle", { cx: "19", cy: "12", r: "1.7" })
                                  ] })
                                }
                              ),
                              menuOpen && /* @__PURE__ */ a3("div", { class: "dv-dropdown-menu is-row-menu", children: [
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      pushLocation({ kind: "file", fileKey });
                                    },
                                    children: "\u67E5\u770B\u6587\u4EF6\u8BE6\u60C5"
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      onDispatchFile(file, health?.nodeId, "\u672C\u673A");
                                    },
                                    children: "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A"
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      onOpenDispatchPicker(file);
                                    },
                                    children: "\u4E92\u4F20\u7ED9\u5176\u4ED6\u8BBE\u5907"
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      setMoveFileKeys([fileKey]);
                                      setMoveDestFolderId(fileFolderMap[fileKey] || "__root__");
                                    },
                                    children: "\u79FB\u52A8\u5230\u6587\u4EF6\u5939"
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      setRenameFileTarget(file);
                                      setRenameFileValue(displayName);
                                    },
                                    children: [
                                      /* @__PURE__ */ a3("span", { children: "\u91CD\u547D\u540D\u663E\u793A\u540D" }),
                                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "F2" })
                                    ]
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      handleMoveToVault([fileKey]);
                                    },
                                    children: "\u79FB\u5165\u9690\u85CF\u7A7A\u95F4"
                                  }
                                ),
                                /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item is-danger",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      handleMoveToTrash([fileKey]);
                                    },
                                    children: [
                                      /* @__PURE__ */ a3("span", { children: "\u79FB\u5165\u56DE\u6536\u7AD9" }),
                                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "Del" })
                                    ]
                                  }
                                ),
                                file.contentHash && /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      handleCopyHash(file.contentHash);
                                    },
                                    children: "\u590D\u5236 SHA-256 \u6307\u7EB9"
                                  }
                                ),
                                matchedHist?.savedPath && /* @__PURE__ */ a3(
                                  "button",
                                  {
                                    type: "button",
                                    class: "dv-dropdown-item",
                                    onClick: () => {
                                      setOpenRowMenuId(null);
                                      void window.fognasDesktop.revealPath(matchedHist.savedPath);
                                    },
                                    children: isMac ? "\u5728 Finder \u4E2D\u663E\u793A" : "\u6253\u5F00\u672C\u673A\u4F4D\u7F6E"
                                  }
                                )
                              ] })
                            ] })
                          ] })
                        ] }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-size dv-muted-cell", children: formatNetdiskSize(file.sizeBytes) }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-type dv-muted-cell", children: describeFileType(file.fileName) }),
                        /* @__PURE__ */ a3("div", { class: "dv-col-time dv-muted-cell", children: formatDotDate2(file.updatedAt) })
                      ]
                    },
                    rowId
                  );
                })
              ] })
            ] }) : (
              /* ==================== GRID VIEW ==================== */
              /* @__PURE__ */ a3("div", { class: "dv-grid-wrap", children: [
                /* @__PURE__ */ a3("div", { class: "dv-grid-summary", children: [
                  /* @__PURE__ */ a3("label", { class: "dv-checkbox-wrap", style: { marginRight: "6px" }, children: /* @__PURE__ */ a3("input", { type: "checkbox", checked: allChecked, onChange: toggleSelectAll, "aria-label": "\u5168\u9009" }) }),
                  /* @__PURE__ */ a3("span", { children: [
                    "\u5DF2\u5168\u90E8\u52A0\u8F7D\uFF0C\u5171 ",
                    totalVisibleCount,
                    " \u4E2A"
                  ] })
                ] }),
                totalVisibleCount === 0 ? /* @__PURE__ */ a3("div", { class: "dv-empty-state", children: [
                  /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 52 }),
                  /* @__PURE__ */ a3("div", { class: "dv-empty-title", children: "\u5F53\u524D\u76EE\u5F55\u4E3A\u7A7A" })
                ] }) : /* @__PURE__ */ a3("div", { class: "dv-grid-cards", children: [
                  visibleFolders.map((folder) => {
                    const rowId = `folder:${folder.id}`;
                    const checked = selectedIds.has(rowId);
                    const fstat = folderStatsById.get(folder.id);
                    const isDropHere = dropTargetId === folder.id;
                    return /* @__PURE__ */ a3(
                      "div",
                      {
                        class: `dv-grid-card ${checked ? "is-selected" : ""} ${isDropHere ? "is-drop-target" : ""}`,
                        draggable: true,
                        onDragStart: (e3) => startDragFolder(e3, folder.id),
                        onDragEnd: endInternalDrag,
                        onDragOver: (e3) => {
                          if (!dragPayload) return;
                          if (dragPayload.folderIds.some((fid) => isFolderDescendant(folder.id, fid))) return;
                          e3.preventDefault();
                          e3.stopPropagation();
                          setDropTargetId(folder.id);
                        },
                        onDragLeave: () => {
                          if (dropTargetId === folder.id) setDropTargetId(null);
                        },
                        onDrop: (e3) => handleDropIntoFolder(e3, folder.id),
                        onContextMenu: (e3) => openContextMenu(e3, { kind: "folder", folder }),
                        onClick: () => pushLocation({ kind: "folder", folderId: folder.id }),
                        children: [
                          /* @__PURE__ */ a3("label", { class: "dv-grid-check", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3("input", { type: "checkbox", checked, onChange: () => toggleSelectOne(rowId) }) }),
                          fstat && fstat.count > 0 && /* @__PURE__ */ a3(
                            "button",
                            {
                              type: "button",
                              class: "dv-grid-dl-btn",
                              title: "\u9AD8\u901F\u4E0B\u8F7D\u6574\u4E2A\u6587\u4EF6\u5939",
                              onClick: (e3) => {
                                e3.stopPropagation();
                                handleDownloadFolder(folder);
                              },
                              children: "\u2193"
                            }
                          ),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 56 }) }),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-name", title: folder.name, children: folder.name }),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-meta", children: isDropHere ? "\u677E\u5F00\u79FB\u5165\u6B64\u76EE\u5F55" : fstat && fstat.count > 0 ? `${fstat.count} \u9879` : "\u7A7A\u6587\u4EF6\u5939" })
                        ]
                      },
                      rowId
                    );
                  }),
                  visibleFiles.map((file) => {
                    const fileKey = getFileKey2(file);
                    const displayName = getDisplayName(file);
                    const rowId = `file:${fileKey}`;
                    const checked = selectedIds.has(rowId);
                    return /* @__PURE__ */ a3(
                      "div",
                      {
                        class: `dv-grid-card ${checked ? "is-selected" : ""}`,
                        draggable: true,
                        onDragStart: (e3) => startDragFile(e3, fileKey),
                        onDragEnd: endInternalDrag,
                        onContextMenu: (e3) => openContextMenu(e3, { kind: "file", file }),
                        onClick: () => pushLocation({
                          kind: "file",
                          fileKey,
                          fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : void 0
                        }),
                        children: [
                          /* @__PURE__ */ a3("label", { class: "dv-grid-check", onClick: (e3) => e3.stopPropagation(), children: /* @__PURE__ */ a3("input", { type: "checkbox", checked, onChange: () => toggleSelectOne(rowId) }) }),
                          /* @__PURE__ */ a3(
                            "button",
                            {
                              type: "button",
                              class: "dv-grid-dl-btn",
                              title: "\u9AD8\u901F\u4E0B\u8F7D",
                              onClick: (e3) => {
                                e3.stopPropagation();
                                onDispatchFile(file, health?.nodeId, "\u672C\u673A");
                              },
                              children: "\u2193"
                            }
                          ),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-icon", children: /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(file.fileName), size: 54 }) }),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-name", title: displayName, children: displayName }),
                          /* @__PURE__ */ a3("div", { class: "dv-grid-meta", children: [
                            formatNetdiskSize(file.sizeBytes),
                            " \xB7 ",
                            describeFileType(file.fileName)
                          ] })
                        ]
                      },
                      rowId
                    );
                  })
                ] })
              ] })
            )
          ] })
        ),
        newFolderOpen && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
          if (e3.target === e3.currentTarget) setNewFolderOpen(false);
        }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "420px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u65B0\u5EFA\u6587\u4EF6\u5939", children: [
          /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
            /* @__PURE__ */ a3("div", { children: [
              /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u65B0\u5EFA\u6587\u4EF6\u5939" }),
              /* @__PURE__ */ a3("div", { class: "home-sub", children: [
                "\u4F4D\u7F6E\uFF1A",
                newFolderParentId ? folderById.get(newFolderParentId)?.name || "\u5B50\u76EE\u5F55" : "\u5168\u90E8\u6587\u4EF6\u6839\u76EE\u5F55"
              ] })
            ] }),
            /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setNewFolderOpen(false), children: "\u2715" })
          ] }),
          /* @__PURE__ */ a3(
            "input",
            {
              class: "ui-input",
              placeholder: "\u4F8B\u5982\uFF1A\u2014\u2014\u5907\u4EFD\u2014\u2014 \u6216 \u9AD8\u6E05\u89C6\u9891",
              value: newFolderName,
              autoFocus: true,
              onInput: (e3) => setNewFolderName(e3.target.value),
              onKeyDown: (e3) => {
                if (e3.key === "Enter") handleCreateFolder();
              }
            }
          ),
          /* @__PURE__ */ a3("div", { class: "form-actions", children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setNewFolderOpen(false), children: "\u53D6\u6D88" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: handleCreateFolder, children: "\u521B\u5EFA" })
          ] })
        ] }) }),
        renameFolderTarget && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
          if (e3.target === e3.currentTarget) setRenameFolderTarget(null);
        }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "420px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u91CD\u547D\u540D\u6587\u4EF6\u5939", children: [
          /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
            /* @__PURE__ */ a3("div", { children: [
              /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u91CD\u547D\u540D\u6587\u4EF6\u5939" }),
              /* @__PURE__ */ a3("div", { class: "home-sub", children: [
                "\u539F\u540D\u79F0\uFF1A",
                renameFolderTarget.name
              ] })
            ] }),
            /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setRenameFolderTarget(null), children: "\u2715" })
          ] }),
          /* @__PURE__ */ a3(
            "input",
            {
              class: "ui-input",
              value: renameFolderValue,
              autoFocus: true,
              onInput: (e3) => setRenameFolderValue(e3.target.value),
              onKeyDown: (e3) => {
                if (e3.key === "Enter") handleRenameFolder();
              }
            }
          ),
          /* @__PURE__ */ a3("div", { class: "form-actions", children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setRenameFolderTarget(null), children: "\u53D6\u6D88" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: handleRenameFolder, children: "\u4FDD\u5B58" })
          ] })
        ] }) }),
        moveFileKeys && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
          if (e3.target === e3.currentTarget) setMoveFileKeys(null);
        }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "440px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u79FB\u52A8\u5230\u6587\u4EF6\u5939", children: [
          /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
            /* @__PURE__ */ a3("div", { children: [
              /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u79FB\u52A8\u5230\u6587\u4EF6\u5939" }),
              /* @__PURE__ */ a3("div", { class: "home-sub", children: [
                "\u5DF2\u9009 ",
                moveFileKeys.length,
                " \u4E2A\u6587\u4EF6\uFF0C\u9009\u62E9\u76EE\u6807\u76EE\u5F55"
              ] })
            ] }),
            /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setMoveFileKeys(null), children: "\u2715" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "dv-folder-picker", children: [
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `dv-folder-pick-row ${moveDestFolderId === "__root__" ? "is-active" : ""}`,
                onClick: () => setMoveDestFolderId("__root__"),
                children: [
                  /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 24 }),
                  /* @__PURE__ */ a3("span", { children: "\u5168\u90E8\u6587\u4EF6\uFF08\u6839\u76EE\u5F55\uFF09" })
                ]
              }
            ),
            folders.map((fld) => /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `dv-folder-pick-row ${moveDestFolderId === fld.id ? "is-active" : ""}`,
                onClick: () => setMoveDestFolderId(fld.id),
                children: [
                  /* @__PURE__ */ a3(DriveItemIcon, { kind: "folder", size: 24 }),
                  /* @__PURE__ */ a3("span", { children: fld.name })
                ]
              },
              fld.id
            )),
            folders.length === 0 && /* @__PURE__ */ a3("div", { class: "cell-sub", style: { padding: "8px 4px" }, children: "\u8FD8\u6CA1\u6709\u81EA\u5B9A\u4E49\u6587\u4EF6\u5939\uFF0C\u53EF\u5148\u70B9\u51FB\u5DE5\u5177\u680F\u300C\u65B0\u5EFA\u6587\u4EF6\u5939\u300D\u521B\u5EFA\u76EE\u5F55\u3002" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "form-actions", children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setMoveFileKeys(null), children: "\u53D6\u6D88" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: handleConfirmMoveFiles, children: "\u786E\u8BA4\u79FB\u52A8" })
          ] })
        ] }) }),
        renameFileTarget && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
          if (e3.target === e3.currentTarget) setRenameFileTarget(null);
        }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "440px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u91CD\u547D\u540D\u6587\u4EF6\u663E\u793A\u540D", children: [
          /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
            /* @__PURE__ */ a3("div", { children: [
              /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u91CD\u547D\u540D\u663E\u793A\u540D" }),
              /* @__PURE__ */ a3("div", { class: "home-sub", children: [
                "\u539F NAS \u6587\u4EF6\u540D\uFF1A",
                renameFileTarget.fileName,
                "\uFF08\u7559\u7A7A\u53EF\u6062\u590D\u539F\u540D\uFF09"
              ] })
            ] }),
            /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setRenameFileTarget(null), children: "\u2715" })
          ] }),
          /* @__PURE__ */ a3(
            "input",
            {
              class: "ui-input",
              value: renameFileValue,
              autoFocus: true,
              onInput: (e3) => setRenameFileValue(e3.target.value),
              onKeyDown: (e3) => {
                if (e3.key === "Enter") handleRenameFile();
              }
            }
          ),
          /* @__PURE__ */ a3("div", { class: "form-actions", children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setRenameFileTarget(null), children: "\u53D6\u6D88" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "dv-btn-blue", onClick: handleRenameFile, children: "\u4FDD\u5B58" })
          ] })
        ] }) }),
        contextMenu && /* @__PURE__ */ a3(
          "div",
          {
            class: "dv-context-menu",
            style: { left: `${contextMenu.x}px`, top: `${contextMenu.y}px` },
            onClick: (e3) => e3.stopPropagation(),
            children: contextMenu.target.kind === "folder" ? (() => {
              const fld = contextMenu.target.folder;
              const fStat = folderStatsById.get(fld.id);
              const fCount = fStat?.count ?? 0;
              const fAvail = fStat?.availableCount ?? 0;
              return /* @__PURE__ */ a3($, { children: [
                /* @__PURE__ */ a3("div", { class: "dv-ctx-header", title: fld.name, children: fld.name }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      pushLocation({ kind: "folder", folderId: fld.id });
                    },
                    children: [
                      /* @__PURE__ */ a3("span", { children: "\u6253\u5F00\u6587\u4EF6\u5939" }),
                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "Enter" })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      setNewFolderParentId(fld.id);
                      setNewFolderName("");
                      setNewFolderOpen(true);
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u65B0\u5EFA\u5B50\u6587\u4EF6\u5939" })
                  }
                ),
                /* @__PURE__ */ a3("div", { class: "dv-ctx-sep" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    disabled: fAvail === 0,
                    onClick: () => {
                      setContextMenu(null);
                      handleDownloadFolder(fld);
                    },
                    children: /* @__PURE__ */ a3("span", { children: fAvail < fCount ? `\u9AD8\u901F\u4E0B\u8F7D\u53EF\u62C9\u53D6\u6587\u4EF6 (${fAvail}/${fCount})` : `\u9AD8\u901F\u4E0B\u8F7D\u6574\u4E2A\u6587\u4EF6\u5939 (${fAvail})` })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    disabled: fAvail === 0,
                    onClick: () => {
                      setContextMenu(null);
                      handleSendFolder(fld);
                    },
                    children: /* @__PURE__ */ a3("span", { children: [
                      "\u6574\u76EE\u5F55\u4E92\u4F20\u7ED9\u8BBE\u5907 (",
                      fAvail,
                      ")"
                    ] })
                  }
                ),
                /* @__PURE__ */ a3("div", { class: "dv-ctx-sep" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      setRenameFolderTarget(fld);
                      setRenameFolderValue(fld.name);
                    },
                    children: [
                      /* @__PURE__ */ a3("span", { children: "\u91CD\u547D\u540D" }),
                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "F2" })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item is-danger",
                    disabled: fCount === 0,
                    onClick: () => {
                      setContextMenu(null);
                      const filesInDir = collectFilesInFolder(fld.id);
                      if (filesInDir.length > 0) {
                        handleMoveToTrash(filesInDir.map((f4) => getFileKey2(f4)));
                      }
                    },
                    children: /* @__PURE__ */ a3("span", { children: [
                      "\u76EE\u5F55\u5185\u6587\u4EF6\u79FB\u5165\u56DE\u6536\u7AD9 (",
                      fCount,
                      ")"
                    ] })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item is-danger",
                    onClick: () => {
                      setContextMenu(null);
                      handleDeleteFolder(fld);
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u79FB\u9664\u6587\u4EF6\u5939\uFF08\u4FDD\u7559\u6587\u4EF6\uFF09" })
                  }
                )
              ] });
            })() : (() => {
              const f4 = contextMenu.target.file;
              const fk = getFileKey2(f4);
              const dname = getDisplayName(f4);
              const isStar = starredSet.has(fk);
              const hist = f4.contentHash ? historyByHash.get(f4.contentHash) : void 0;
              return /* @__PURE__ */ a3($, { children: [
                /* @__PURE__ */ a3("div", { class: "dv-ctx-header", title: dname, children: dname }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      pushLocation({
                        kind: "file",
                        fileKey: fk,
                        fromDeviceLabel: currentLoc.kind === "device" ? currentLoc.deviceLabel : void 0
                      });
                    },
                    children: [
                      /* @__PURE__ */ a3("span", { children: "\u67E5\u770B\u6587\u4EF6\u8BE6\u60C5" }),
                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "Enter" })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    disabled: f4.available === false,
                    onClick: () => {
                      setContextMenu(null);
                      onDispatchFile(f4, health?.nodeId, "\u672C\u673A");
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A" })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    disabled: f4.available === false,
                    onClick: () => {
                      setContextMenu(null);
                      onOpenDispatchPicker(f4);
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u4E92\u4F20\u7ED9\u4E92\u8054\u8BBE\u5907" })
                  }
                ),
                /* @__PURE__ */ a3("div", { class: "dv-ctx-sep" }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      setMoveFileKeys(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey2(sf)) : [fk]);
                      setMoveDestFolderId(fileFolderMap[fk] || "__root__");
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u79FB\u52A8\u5230\u6587\u4EF6\u5939" })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      setRenameFileTarget(f4);
                      setRenameFileValue(dname);
                    },
                    children: [
                      /* @__PURE__ */ a3("span", { children: "\u91CD\u547D\u540D\u663E\u793A\u540D" }),
                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "F2" })
                    ]
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      toggleStar(fk, dname);
                    },
                    children: /* @__PURE__ */ a3("span", { children: isStar ? "\u53D6\u6D88\u5FEB\u6377\u8BBF\u95EE" : "\u52A0\u5165\u5FEB\u6377\u8BBF\u95EE" })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      handleMoveToVault(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey2(sf)) : [fk]);
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u79FB\u5165\u9690\u85CF\u7A7A\u95F4" })
                  }
                ),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item is-danger",
                    onClick: () => {
                      setContextMenu(null);
                      handleMoveToTrash(selectedFiles.length > 1 ? selectedFiles.map((sf) => getFileKey2(sf)) : [fk]);
                    },
                    children: [
                      /* @__PURE__ */ a3("span", { children: "\u79FB\u5165\u56DE\u6536\u7AD9" }),
                      /* @__PURE__ */ a3("span", { class: "dv-kbd-hint", children: "Del" })
                    ]
                  }
                ),
                f4.contentHash && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      handleCopyHash(f4.contentHash);
                    },
                    children: /* @__PURE__ */ a3("span", { children: "\u590D\u5236 SHA-256 \u6307\u7EB9" })
                  }
                ),
                hist?.savedPath && /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "dv-dropdown-item",
                    onClick: () => {
                      setContextMenu(null);
                      void window.fognasDesktop.revealPath(hist.savedPath);
                    },
                    children: /* @__PURE__ */ a3("span", { children: isMac ? "\u5728 Finder \u4E2D\u663E\u793A" : "\u6253\u5F00\u672C\u673A\u4F4D\u7F6E" })
                  }
                )
              ] });
            })()
          }
        ),
        backupModalOpen && /* @__PURE__ */ a3(
          AutoBackupModal,
          {
            rules: backupRules,
            meshDevices,
            defaultTargetDevice,
            folders,
            onClose: () => setBackupModalOpen(false),
            onAddRule: onAddBackupRule,
            onUpdateRule: onUpdateBackupRule,
            onDeleteRule: onDeleteBackupRule,
            onScanRule: onScanBackupRule,
            onToast
          }
        ),
        cloudAddModalOpen && /* @__PURE__ */ a3(
          CloudAddModal,
          {
            meshDevices,
            defaultTargetDevice,
            initialTargetNodeId: sendTargetDevice,
            folders,
            initialFolderId: currentFolderId,
            activeTransfers,
            history,
            onClose: () => setCloudAddModalOpen(false),
            onProbeUrls: onProbeCloudAdd,
            onStartCloudAdd,
            onCancelTransfer,
            onNavigateTransfers: () => onNavigateTab("transfers"),
            onToast
          }
        )
      ]
    }
  );
}

// src/desktop/renderer/HomeView.tsx
function formatStorageGb3(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${Math.round(gb)} GB`;
}
function storageUsedPct3(freeGb, totalGb) {
  if (!totalGb || freeGb === void 0 || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((totalGb - freeGb) / totalGb * 100)));
}
function timeGreeting() {
  const h3 = (/* @__PURE__ */ new Date()).getHours();
  if (h3 < 6) return "\u591C\u6DF1\u4E86";
  if (h3 < 12) return "\u65E9\u4E0A\u597D";
  if (h3 < 14) return "\u4E2D\u5348\u597D";
  if (h3 < 18) return "\u4E0B\u5348\u597D";
  return "\u665A\u4E0A\u597D";
}
function deviceKindLabel3(kind) {
  if (kind === "nas") return "\u79C1\u6709 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}
function MinimalFileGlyph({ fileName }) {
  const kind = inferDriveVisualKind(fileName);
  const ext = fileName.includes(".") ? fileName.split(".").pop().slice(0, 4).toUpperCase() : "";
  return /* @__PURE__ */ a3("span", { class: `hm-file-glyph is-${kind}`, "aria-hidden": "true", children: [
    kind === "video" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: [
      /* @__PURE__ */ a3("rect", { x: "3", y: "5", width: "18", height: "14", rx: "2.5" }),
      /* @__PURE__ */ a3("path", { d: "M10.2 9.4l4.6 2.6-4.6 2.6V9.4z", fill: "currentColor", stroke: "none" })
    ] }) : kind === "image" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: [
      /* @__PURE__ */ a3("rect", { x: "3.5", y: "4.5", width: "17", height: "15", rx: "2.5" }),
      /* @__PURE__ */ a3("circle", { cx: "9", cy: "9.5", r: "1.3", fill: "currentColor", stroke: "none" }),
      /* @__PURE__ */ a3("path", { d: "M4.5 16.5l4.5-4.2 3.2 2.8 2.8-2.4 4.5 3.8", "stroke-linecap": "round", "stroke-linejoin": "round" })
    ] }) : kind === "archive" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: [
      /* @__PURE__ */ a3("rect", { x: "4", y: "4", width: "16", height: "16", rx: "2.5" }),
      /* @__PURE__ */ a3("path", { d: "M12 4v16M10 8h2m0 3h2m-4 3h2", "stroke-linecap": "round" })
    ] }) : kind === "audio" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: [
      /* @__PURE__ */ a3("path", { d: "M9 17.5V7l10-2v10.5", "stroke-linecap": "round", "stroke-linejoin": "round" }),
      /* @__PURE__ */ a3("circle", { cx: "6.5", cy: "17.5", r: "2.2" }),
      /* @__PURE__ */ a3("circle", { cx: "16.5", cy: "15.5", r: "2.2" })
    ] }) : /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: [
      /* @__PURE__ */ a3("path", { d: "M6.5 3.5h7.5L18.5 8v12.5a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-16a1 1 0 0 1 1-1z", "stroke-linejoin": "round" }),
      /* @__PURE__ */ a3("path", { d: "M14 3.5V8h4.5M8.5 12.5h7M8.5 16h5", "stroke-linecap": "round" })
    ] }),
    ext && /* @__PURE__ */ a3("span", { class: "hm-file-ext", children: ext })
  ] });
}
function MinimalDeviceGlyph({ kind }) {
  return /* @__PURE__ */ a3("span", { class: "hm-dev-glyph", "aria-hidden": "true", children: kind === "nas" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.65", children: [
    /* @__PURE__ */ a3("rect", { x: "3.5", y: "4", width: "17", height: "6.5", rx: "1.6" }),
    /* @__PURE__ */ a3("rect", { x: "3.5", y: "13.5", width: "17", height: "6.5", rx: "1.6" }),
    /* @__PURE__ */ a3("circle", { cx: "7.2", cy: "7.25", r: "0.95", fill: "currentColor", stroke: "none" }),
    /* @__PURE__ */ a3("circle", { cx: "7.2", cy: "16.75", r: "0.95", fill: "currentColor", stroke: "none" }),
    /* @__PURE__ */ a3("path", { d: "M11.5 7.25h5.5M11.5 16.75h5.5", "stroke-linecap": "round" })
  ] }) : kind === "macos" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.65", children: [
    /* @__PURE__ */ a3("rect", { x: "4", y: "5", width: "16", height: "11", rx: "1.8" }),
    /* @__PURE__ */ a3("path", { d: "M2.5 19h19", "stroke-linecap": "round" })
  ] }) : /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.65", children: [
    /* @__PURE__ */ a3("rect", { x: "3.5", y: "4.5", width: "17", height: "11.5", rx: "1.8" }),
    /* @__PURE__ */ a3("path", { d: "M9 19.5h6M12 16v3.5", "stroke-linecap": "round" })
  ] }) });
}
function HomeView({
  health,
  defaultTargetDevice,
  meshDevices,
  activeTransfers,
  homeRecentFiles,
  driveCatalog,
  backupRules,
  traffic,
  totalCarriedBytes,
  dispatchingHash,
  isMac,
  onQuickUpload,
  onDispatchFile,
  onNavigateTab,
  onOpenAddDevice
}) {
  const onlineCount = meshDevices.filter((d3) => d3.online).length;
  const folders = driveCatalog?.folders ?? [];
  const fileFolders = driveCatalog?.fileFolders ?? {};
  const fileAliases = driveCatalog?.fileAliases ?? {};
  const fileTags = driveCatalog?.fileTags ?? {};
  const enabledBackups = backupRules.filter((r3) => r3.enabled).length;
  const totalGb = defaultTargetDevice.storageTotalGb ?? 0;
  const freeGb = defaultTargetDevice.storageFreeGb ?? 0;
  const usedGb = totalGb > 0 ? Math.max(0, totalGb - freeGb) : 0;
  const nasUsedPct = storageUsedPct3(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb);
  const totalCloudBytes = w2(
    () => homeRecentFiles.reduce((acc, f4) => acc + (f4.sizeBytes || 0), 0),
    [homeRecentFiles]
  );
  const topFolders = w2(() => {
    const counts = /* @__PURE__ */ new Map();
    for (const f4 of homeRecentFiles) {
      const fk = f4.contentHash || f4.fileName;
      const fid = fileFolders[fk];
      if (!fid) continue;
      const cur = counts.get(fid) || { count: 0, bytes: 0 };
      cur.count += 1;
      cur.bytes += f4.sizeBytes || 0;
      counts.set(fid, cur);
    }
    return folders.filter((fld) => fld.parentId === null).slice(0, 4).map((fld) => ({
      ...fld,
      count: counts.get(fld.id)?.count ?? 0,
      bytes: counts.get(fld.id)?.bytes ?? 0
    }));
  }, [folders, fileFolders, homeRecentFiles]);
  const cloudSharePct = totalGb > 0 ? Math.min(nasUsedPct, Math.max(totalCloudBytes > 0 ? 3 : 0, totalCloudBytes / 1024 ** 3 / totalGb * 100)) : 0;
  const nasRestPct = Math.max(0, nasUsedPct - cloudSharePct);
  return /* @__PURE__ */ a3("section", { class: "hm-stage", children: [
    /* @__PURE__ */ a3("header", { class: "hm-header", children: [
      /* @__PURE__ */ a3("div", { class: "hm-header-left", children: [
        /* @__PURE__ */ a3("h1", { class: "hm-greeting", children: [
          timeGreeting(),
          "\uFF0C\u5DE5\u4F5C\u53F0\u5DF2\u5C31\u7EEA"
        ] }),
        /* @__PURE__ */ a3("div", { class: "hm-subtitle", children: [
          /* @__PURE__ */ a3("span", { class: "hm-live-pill", children: [
            /* @__PURE__ */ a3("span", { class: `status-dot ${onlineCount > 0 ? "dot-ok" : "dot-idle"}` }),
            onlineCount,
            " / ",
            meshDevices.length,
            " \u53F0\u8BBE\u5907\u5728\u7EBF"
          ] }),
          /* @__PURE__ */ a3("span", { class: "hm-dot-sep", children: "\xB7" }),
          /* @__PURE__ */ a3("span", { children: [
            "\u9ED8\u8BA4\u5B58\u50A8\u5E93\uFF1A",
            defaultTargetDevice.name
          ] }),
          /* @__PURE__ */ a3("span", { class: "hm-dot-sep", children: "\xB7" }),
          /* @__PURE__ */ a3("span", { children: enabledBackups > 0 ? `\u81EA\u52A8\u5907\u4EFD\u76D1\u542C\u4E2D (${enabledBackups})` : "\u624B\u52A8\u5907\u4EFD\u6A21\u5F0F" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "hm-header-actions", children: [
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-btn-primary", onClick: () => onQuickUpload(), children: [
          /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2.1", children: /* @__PURE__ */ a3("path", { d: "M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
          "\u4E0A\u4F20\u6587\u4EF6"
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-btn-secondary", onClick: () => onNavigateTab("drive"), children: "\u6253\u5F00\u4E91\u76D8" })
      ] })
    ] }),
    activeTransfers.length > 0 && /* @__PURE__ */ a3("div", { class: "hm-live-strip", onClick: () => onNavigateTab("transfers"), children: [
      /* @__PURE__ */ a3("div", { class: "hm-live-strip-top", children: [
        /* @__PURE__ */ a3("div", { class: "hm-live-strip-left", children: [
          /* @__PURE__ */ a3("span", { class: "hm-pulse-dot" }),
          /* @__PURE__ */ a3("strong", { children: [
            "\u6B63\u5728\u9AD8\u901F\u4F20\u8F93 ",
            activeTransfers.length,
            " \u4E2A\u6587\u4EF6 \xB7",
            " ",
            health ? `${health.aggregateSpeedMbps.toFixed(1)} Mbps` : "--"
          ] }),
          /* @__PURE__ */ a3("span", { class: "hm-muted", children: [
            activeTransfers[0].fileName,
            " \xB7 \u5269\u4F59 ",
            formatEta(activeTransfers[0].etaSeconds)
          ] })
        ] }),
        /* @__PURE__ */ a3("span", { class: "hm-link", children: "\u67E5\u770B\u961F\u5217 \u2192" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "hm-thin-track", children: /* @__PURE__ */ a3("div", { class: "hm-thin-fill", style: { width: `${Math.max(3, activeTransfers[0].progressPct)}%` } }) })
    ] }),
    /* @__PURE__ */ a3("div", { class: "hm-bento-top", children: [
      /* @__PURE__ */ a3("div", { class: "hm-card hm-storage-card", children: [
        /* @__PURE__ */ a3("div", { class: "hm-card-head", children: [
          /* @__PURE__ */ a3("span", { class: "hm-card-eyebrow", children: "\u5B58\u50A8\u4E0E\u4F20\u8F93\u6982\u89C8" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "hm-link", onClick: () => onNavigateTab("dashboard"), children: "\u5B8C\u6574\u7EDF\u8BA1 \u2192" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "hm-storage-hero", children: [
          /* @__PURE__ */ a3("div", { class: "hm-storage-big", children: [
            /* @__PURE__ */ a3("strong", { children: formatStorageGb3(defaultTargetDevice.storageFreeGb) }),
            /* @__PURE__ */ a3("span", { children: "\u53EF\u7528\u7A7A\u95F4" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "hm-storage-ratio", children: [
            /* @__PURE__ */ a3("span", { children: [
              "\u5DF2\u7528 ",
              formatStorageGb3(usedGb),
              " / \u5171 ",
              formatStorageGb3(totalGb)
            ] }),
            /* @__PURE__ */ a3("strong", { children: [
              nasUsedPct,
              "%"
            ] })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "hm-bar-track", role: "img", "aria-label": "\u9ED8\u8BA4\u5B58\u50A8\u5E93\u7A7A\u95F4\u5360\u7528", children: [
          cloudSharePct > 0 && /* @__PURE__ */ a3(
            "div",
            {
              class: "hm-bar-seg is-cloud",
              style: { width: `${cloudSharePct}%` },
              title: `\u4E91\u76D8\u6587\u4EF6\uFF1A${formatBytes(totalCloudBytes)}`
            }
          ),
          nasRestPct > 0 && /* @__PURE__ */ a3(
            "div",
            {
              class: "hm-bar-seg is-nas",
              style: { width: `${nasRestPct}%` },
              title: `NAS \u5176\u4ED6\u7A7A\u95F4\uFF1A${formatStorageGb3(usedGb)}`
            }
          )
        ] }),
        /* @__PURE__ */ a3("div", { class: "hm-metrics-row", children: [
          /* @__PURE__ */ a3("div", { class: "hm-metric-cell", onClick: () => onNavigateTab("drive"), children: [
            /* @__PURE__ */ a3("span", { class: "hm-metric-k", children: "\u4E91\u7AEF\u6587\u4EF6" }),
            /* @__PURE__ */ a3("strong", { class: "hm-metric-v", children: [
              homeRecentFiles.length,
              " \u9879"
            ] }),
            /* @__PURE__ */ a3("span", { class: "hm-metric-s", children: formatBytes(totalCloudBytes) })
          ] }),
          /* @__PURE__ */ a3("div", { class: "hm-metric-cell", onClick: () => onNavigateTab("dashboard"), children: [
            /* @__PURE__ */ a3("span", { class: "hm-metric-k", children: "\u8FD1 7 \u65E5\u541E\u5410" }),
            /* @__PURE__ */ a3("strong", { class: "hm-metric-v", children: traffic ? `${traffic.totalGb.toFixed(2)} GiB` : formatBytes(totalCarriedBytes) }),
            /* @__PURE__ */ a3("span", { class: "hm-metric-s", children: traffic ? `\u5747\u901F ${traffic.avgMbps.toFixed(1)} Mbps` : "\u5B9E\u65F6\u7EDF\u8BA1" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "hm-metric-cell", onClick: () => onNavigateTab("transfers"), children: [
            /* @__PURE__ */ a3("span", { class: "hm-metric-k", children: "\u5B9E\u65F6\u901F\u7387" }),
            /* @__PURE__ */ a3("strong", { class: "hm-metric-v", children: health ? `${health.aggregateSpeedMbps.toFixed(1)} Mbps` : "0.0 Mbps" }),
            /* @__PURE__ */ a3("span", { class: "hm-metric-s", children: activeTransfers.length > 0 ? `${activeTransfers.length} \u4E2A\u4EFB\u52A1\u4E2D` : "\u5F53\u524D\u7A7A\u95F2" })
          ] })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "hm-quick-dock", children: [
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-dock-tile", onClick: () => onQuickUpload(), children: [
          /* @__PURE__ */ a3("span", { class: "hm-dock-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.75", children: [
            /* @__PURE__ */ a3("path", { d: "M12 15V4m0 0L7.5 8.5M12 4l4.5 4.5", "stroke-linecap": "round", "stroke-linejoin": "round" }),
            /* @__PURE__ */ a3("path", { d: "M4 17v1.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V17", "stroke-linecap": "round" })
          ] }) }),
          /* @__PURE__ */ a3("div", { class: "hm-dock-text", children: [
            /* @__PURE__ */ a3("strong", { children: "\u4E0A\u4F20\u6587\u4EF6" }),
            /* @__PURE__ */ a3("span", { children: [
              "\u76F4\u5B58 ",
              defaultTargetDevice.name
            ] })
          ] })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-dock-tile", onClick: () => onNavigateTab("drive"), children: [
          /* @__PURE__ */ a3("span", { class: "hm-dock-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.75", children: /* @__PURE__ */ a3("path", { d: "M3.5 7.5a2 2 0 0 1 2-2h4.2l2 2h6.8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-10z", "stroke-linejoin": "round" }) }) }),
          /* @__PURE__ */ a3("div", { class: "hm-dock-text", children: [
            /* @__PURE__ */ a3("strong", { children: "\u6211\u7684\u4E91\u76D8" }),
            /* @__PURE__ */ a3("span", { children: [
              folders.length,
              " \u4E2A\u76EE\u5F55 \xB7 \u9884\u89C8\u4E0E\u62C9\u53D6"
            ] })
          ] })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-dock-tile", onClick: () => onNavigateTab("transfers"), children: [
          /* @__PURE__ */ a3("span", { class: "hm-dock-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.75", children: /* @__PURE__ */ a3("path", { d: "M7 17V5m0 0L3.5 8.5M7 5l3.5 3.5M17 7v12m0 0l-3.5-3.5M17 19l3.5-3.5", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) }),
          /* @__PURE__ */ a3("div", { class: "hm-dock-text", children: [
            /* @__PURE__ */ a3("strong", { children: "\u4F20\u8F93\u961F\u5217" }),
            /* @__PURE__ */ a3("span", { children: activeTransfers.length > 0 ? `${activeTransfers.length} \u9879\u8FDB\u884C\u4E2D` : "\u5F53\u524D\u7A7A\u95F2 \xB7 \u6D3B\u52A8\u8BB0\u5F55" })
          ] })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "hm-dock-tile", onClick: () => onNavigateTab("devices"), children: [
          /* @__PURE__ */ a3("span", { class: "hm-dock-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.75", children: [
            /* @__PURE__ */ a3("rect", { x: "3", y: "4.5", width: "12", height: "9", rx: "1.8" }),
            /* @__PURE__ */ a3("path", { d: "M7 16.5h4", "stroke-linecap": "round" }),
            /* @__PURE__ */ a3("rect", { x: "14.5", y: "10", width: "6.5", height: "9.5", rx: "1.4" })
          ] }) }),
          /* @__PURE__ */ a3("div", { class: "hm-dock-text", children: [
            /* @__PURE__ */ a3("strong", { children: "\u8BBE\u5907\u4E92\u8054" }),
            /* @__PURE__ */ a3("span", { children: [
              onlineCount,
              " \u53F0\u5728\u7EBF \xB7 ",
              isMac ? "macOS" : "Windows",
              " / NAS"
            ] })
          ] })
        ] })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "hm-bento-bottom", children: [
      /* @__PURE__ */ a3("div", { class: "hm-card hm-list-card", children: [
        /* @__PURE__ */ a3("div", { class: "hm-card-head", children: [
          /* @__PURE__ */ a3("span", { class: "hm-card-eyebrow", children: "\u6700\u8FD1\u6587\u4EF6" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "hm-link", onClick: () => onNavigateTab("drive"), children: [
            "\u67E5\u770B\u5168\u90E8 ",
            homeRecentFiles.length,
            " \u9879 \u2192"
          ] })
        ] }),
        homeRecentFiles.length === 0 ? /* @__PURE__ */ a3("div", { class: "hm-empty-inline", children: [
          "\u6682\u65E0\u6587\u4EF6\uFF0C\u70B9\u51FB\u53F3\u4E0A\u89D2\u300C\u4E0A\u4F20\u6587\u4EF6\u300D\u5373\u53EF\u9AD8\u901F\u5B58\u5165 ",
          defaultTargetDevice.name
        ] }) : /* @__PURE__ */ a3("div", { class: "hm-file-rows", children: homeRecentFiles.slice(0, 6).map((file) => {
          const fk = file.contentHash || file.fileName;
          const dname = fileAliases[fk]?.trim() || file.fileName;
          const tags = fileTags[fk] ?? [];
          return /* @__PURE__ */ a3("div", { class: "hm-file-row", onClick: () => onNavigateTab("drive"), children: [
            /* @__PURE__ */ a3(MinimalFileGlyph, { fileName: file.fileName }),
            /* @__PURE__ */ a3("div", { class: "hm-file-main", children: [
              /* @__PURE__ */ a3("div", { class: "hm-file-name-line", children: [
                /* @__PURE__ */ a3("span", { class: "hm-file-name", title: dname, children: dname }),
                tags.slice(0, 1).map((t3) => /* @__PURE__ */ a3("span", { class: "dv-row-tag-chip", children: [
                  "#",
                  t3
                ] }, t3))
              ] }),
              /* @__PURE__ */ a3("div", { class: "hm-file-meta", children: [
                formatBytes(file.sizeBytes),
                " \xB7 ",
                file.storedOnLabel
              ] })
            ] }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "hm-row-action",
                disabled: dispatchingHash === file.contentHash || file.available === false,
                title: "\u9AD8\u901F\u4E0B\u8F7D\u5230\u672C\u673A",
                onClick: (e3) => {
                  e3.stopPropagation();
                  onDispatchFile(file, health?.nodeId, "\u672C\u673A");
                },
                children: dispatchingHash === file.contentHash ? "\u4E0B\u53D1\u4E2D\u2026" : /* @__PURE__ */ a3($, { children: [
                  /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "13", height: "13", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M12 4v11m0 0l-4-4m4 4l4-4M5 19h14", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
                  "\u4E0B\u8F7D"
                ] })
              }
            )
          ] }, fk);
        }) })
      ] }),
      /* @__PURE__ */ a3("div", { class: "hm-side-stack", children: [
        topFolders.length > 0 && /* @__PURE__ */ a3("div", { class: "hm-card hm-list-card", children: [
          /* @__PURE__ */ a3("div", { class: "hm-card-head", children: [
            /* @__PURE__ */ a3("span", { class: "hm-card-eyebrow", children: "\u4E91\u7AEF\u76EE\u5F55" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "hm-link", onClick: () => onNavigateTab("drive"), children: "\u7BA1\u7406\u76EE\u5F55 \u2192" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "hm-folder-rows", children: topFolders.map((fld) => /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "hm-folder-row",
              onClick: () => onNavigateTab("drive"),
              children: [
                /* @__PURE__ */ a3("span", { class: "hm-folder-glyph", "aria-hidden": "true", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.7", children: /* @__PURE__ */ a3("path", { d: "M3.5 7.5a2 2 0 0 1 2-2h4.2l2 2h6.8a2 2 0 0 1 2 2v7.5a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2v-9.5z", "stroke-linejoin": "round" }) }) }),
                /* @__PURE__ */ a3("div", { class: "hm-folder-body", children: [
                  /* @__PURE__ */ a3("strong", { children: fld.name }),
                  /* @__PURE__ */ a3("span", { children: [
                    fld.count,
                    " \u4E2A\u6587\u4EF6 \xB7 ",
                    formatBytes(fld.bytes)
                  ] })
                ] }),
                /* @__PURE__ */ a3("span", { class: "hm-chevron", children: "\u203A" })
              ]
            },
            fld.id
          )) })
        ] }),
        /* @__PURE__ */ a3("div", { class: "hm-card hm-list-card", children: [
          /* @__PURE__ */ a3("div", { class: "hm-card-head", children: [
            /* @__PURE__ */ a3("span", { class: "hm-card-eyebrow", children: "\u4E92\u8054\u8BBE\u5907" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "hm-link", onClick: onOpenAddDevice, children: "+ \u7ED1\u5B9A\u65B0\u8BBE\u5907" })
          ] }),
          /* @__PURE__ */ a3("div", { class: "hm-dev-rows", children: meshDevices.map((dev) => {
            const pct = storageUsedPct3(dev.storageFreeGb, dev.storageTotalGb);
            return /* @__PURE__ */ a3("div", { class: "hm-dev-row", children: [
              /* @__PURE__ */ a3(MinimalDeviceGlyph, { kind: dev.kind }),
              /* @__PURE__ */ a3("div", { class: "hm-dev-body", children: [
                /* @__PURE__ */ a3("div", { class: "hm-dev-title-line", children: [
                  /* @__PURE__ */ a3("span", { class: `status-dot ${dev.online ? "dot-ok" : "dot-idle"}` }),
                  /* @__PURE__ */ a3("strong", { title: dev.name, children: dev.name }),
                  dev.isDefaultTarget && /* @__PURE__ */ a3("span", { class: "hm-pill-mini", children: "\u9ED8\u8BA4" }),
                  dev.isCurrentDevice && /* @__PURE__ */ a3("span", { class: "hm-pill-mini", children: "\u672C\u673A" })
                ] }),
                /* @__PURE__ */ a3("div", { class: "hm-dev-sub", children: [
                  deviceKindLabel3(dev.kind),
                  dev.storageTotalGb ? ` \xB7 \u4F59 ${formatStorageGb3(dev.storageFreeGb)} (${100 - pct}%)` : ` \xB7 ${dev.lastSeenAt}`
                ] })
              ] }),
              /* @__PURE__ */ a3(
                "button",
                {
                  type: "button",
                  class: "hm-row-action",
                  onClick: () => {
                    if (dev.isCurrentDevice) onNavigateTab("drive");
                    else onQuickUpload(dev.nodeId, dev.name);
                  },
                  children: dev.isCurrentDevice ? "\u62C9\u53D6" : "\u4E92\u4F20"
                }
              )
            ] }, dev.nodeId);
          }) })
        ] })
      ] })
    ] })
  ] });
}

// src/desktop/renderer/SettingsView.tsx
var THEME_CARDS = [
  { id: "vibe-matte", name: "Matte \u54D1\u5149", desc: "\u67D4\u548C\u6DF1\u7070\u62A4\u773C", bg: "#14161a", card: "#1d2026", accent: "#3b82f6" },
  { id: "paper", name: "Paper \u6D45\u767D", desc: "\u6E05\u723D\u7F51\u76D8\u6D45\u8272", bg: "#f6f8fb", card: "#ffffff", accent: "#06a7ff" },
  { id: "obsidian", name: "Obsidian \u66DC\u77F3", desc: "\u9AD8\u5BF9\u6BD4\u6DF1\u9ED1", bg: "#090a0d", card: "#14161c", accent: "#38bdf8" },
  { id: "graphite", name: "Graphite \u77F3\u58A8", desc: "\u4E2D\u6027\u84DD\u7070\u5DE5\u4F5C\u53F0", bg: "#171b22", card: "#222834", accent: "#60a5fa" }
];
function formatUptime(sec) {
  if (!sec || sec < 0) return "--";
  const h3 = Math.floor(sec / 3600);
  const m3 = Math.floor(sec % 3600 / 60);
  const s3 = sec % 60;
  if (h3 > 0) return `${h3} \u5C0F\u65F6 ${m3} \u5206\u949F`;
  if (m3 > 0) return `${m3} \u5206 ${s3} \u79D2`;
  return `${s3} \u79D2`;
}
function SettingsView({
  health,
  config,
  meshDevices,
  defaultTargetDevice,
  theme,
  logs,
  isMac,
  onSetDefaultTarget,
  onPickOutputDir,
  onThemeChange,
  onUpdateSettings,
  onOpenAddDevice,
  onRestartDaemon,
  onShutdownAndQuit,
  onToast
}) {
  const [showLogs, setShowLogs] = d2(false);
  const [logLevelFilter, setLogLevelFilter] = d2("all");
  const filteredLogs = w2(() => {
    if (logLevelFilter === "all") return logs;
    return logs.filter((entry) => entry.level === logLevelFilter);
  }, [logs, logLevelFilter]);
  const handleCopyDiag = () => {
    const summary = [
      `FogNAS Desktop v${health?.version || "0.1.0"} (${health?.buildHash || "dev"})`,
      `Platform: ${health?.platform || "--"}/${health?.arch || "--"} | PID: ${health?.pid ?? "--"} | Port: ${health?.port ?? "--"}`,
      `Node: ${health?.nodeId || "--"} | Control: ${health?.controlUrl || "--"}`,
      `Heartbeat: ${health?.lastHeartbeatAt || "--"} ${health?.lastHeartbeatError ? `(err: ${health.lastHeartbeatError})` : "(ok)"}`,
      `OutputDir: ${config?.outputDir || "--"}`
    ].join("\n");
    window.fognasDesktop.writeClipboard(summary);
    onToast("ok", "\u5DF2\u590D\u5236\u8FD0\u884C\u8BCA\u65AD\u6458\u8981\u5230\u526A\u8D34\u677F");
  };
  return /* @__PURE__ */ a3("section", { class: "stage-view narrow-stage dt-page-stack", children: [
    /* @__PURE__ */ a3("div", { class: "section-head", style: { marginTop: 0 }, children: /* @__PURE__ */ a3("div", { children: [
      /* @__PURE__ */ a3("h2", { children: "\u504F\u597D\u4E0E\u5B58\u50A8\u8BBE\u7F6E" }),
      /* @__PURE__ */ a3("div", { class: "cell-sub", style: { marginTop: "2px" }, children: "\u540E\u53F0\u591A\u901A\u9053\u52A0\u901F\u5168\u81EA\u52A8\u8FD0\u884C\uFF0C\u914D\u7F6E\u5373\u65F6\u5199\u5165\u672C\u673A\u5E76\u540C\u6B65\u751F\u6548" })
    ] }) }),
    /* @__PURE__ */ a3("div", { class: "panel-card dt-settings-group", children: [
      /* @__PURE__ */ a3("div", { class: "dt-settings-group-title", children: "\u5B58\u50A8\u4E0E\u4F20\u8F93\u5F15\u64CE" }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u9ED8\u8BA4\u5B58\u5165\u4F4D\u7F6E" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u4E0A\u4F20\u6587\u4EF6\u6216\u4E91\u6DFB\u52A0\u62C9\u53D6\u65F6\u9ED8\u8BA4\u76F4\u5B58\u6B64\u8BBE\u5907\uFF08\u63A8\u8350\u7FA4\u6656 NAS\uFF09" })
        ] }),
        /* @__PURE__ */ a3(
          "select",
          {
            class: "ui-select-compact",
            value: defaultTargetDevice.nodeId,
            onChange: (e3) => {
              const dev = meshDevices.find((d3) => d3.nodeId === e3.target.value);
              if (dev) onSetDefaultTarget(dev);
            },
            children: meshDevices.map((d3) => /* @__PURE__ */ a3("option", { value: d3.nodeId, children: d3.name }, d3.nodeId))
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { style: { minWidth: 0, flex: 1 }, children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u672C\u673A\u4E0B\u8F7D\u4FDD\u5B58\u76EE\u5F55" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", style: { wordBreak: "break-all" }, children: config?.outputDir || "--" })
        ] }),
        /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", flexShrink: 0 }, children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "dv-pill-outline",
              onClick: () => config?.outputDir && void window.fognasDesktop.revealPath(config.outputDir),
              children: isMac ? "Finder \u6253\u5F00" : "\u6253\u5F00\u76EE\u5F55"
            }
          ),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: onPickOutputDir, children: "\u66F4\u6539\u76EE\u5F55" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: [
            "\u540C\u65F6\u4F20\u8F93\u4EFB\u52A1\u4E0A\u9650\uFF1A",
            /* @__PURE__ */ a3("span", { class: "dt-accent-num", children: (config?.maxConcurrentUploads ?? config?.maxConcurrentPlans ?? 0) === 0 ? "\u65E0\u9650\u5236" : config?.maxConcurrentUploads ?? config?.maxConcurrentPlans })
          ] }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "0 \u8868\u793A\u4E0D\u9650\u5236\u5E76\u53D1\uFF0C\u5168\u90E8\u6587\u4EF6\u4E0E\u901A\u9053\u540C\u65F6\u8DD1\u6EE1\u5E26\u5BBD\uFF08\u62C9\u5230 1\u201332 \u53EF\u624B\u52A8\u9650\u6D41\uFF09" })
        ] }),
        /* @__PURE__ */ a3(
          "input",
          {
            class: "dt-range",
            type: "range",
            min: 0,
            max: 32,
            value: config?.maxConcurrentUploads ?? config?.maxConcurrentPlans ?? 0,
            onChange: (e3) => {
              const v3 = Number(e3.target.value);
              void onUpdateSettings({ maxConcurrentPlans: v3, maxConcurrentUploads: v3 });
            }
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: [
            "\u961F\u5217\u81EA\u52A8\u8F6E\u8BE2\u95F4\u9694\uFF1A",
            /* @__PURE__ */ a3("span", { class: "dt-accent-num", children: [
              config?.pollIntervalSec ?? 10,
              " \u79D2"
            ] })
          ] }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u63A7\u5236\u9762\u65B0\u4E0B\u53D1\u4EFB\u52A1\u7684\u81EA\u52A8\u68C0\u67E5\u9891\u7387\uFF083\u201360 \u79D2\uFF09" })
        ] }),
        /* @__PURE__ */ a3(
          "input",
          {
            class: "dt-range",
            type: "range",
            min: 3,
            max: 60,
            value: config?.pollIntervalSec ?? 10,
            onChange: (e3) => void onUpdateSettings({ pollIntervalSec: Number(e3.target.value) })
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u843D\u76D8\u81EA\u52A8\u8FD8\u539F\u539F\u6587\u4EF6\u540D" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u81EA\u52A8\u51C0\u5316\u91CD\u540D\u4E0E\u975E\u6CD5\u5B57\u7B26\uFF0C\u4E0D\u4FDD\u7559\u5185\u90E8 SHA-256 \u6821\u9A8C\u540D" })
        ] }),
        /* @__PURE__ */ a3("label", { class: "dt-switch", children: [
          /* @__PURE__ */ a3(
            "input",
            {
              type: "checkbox",
              checked: Boolean(config?.preserveFilename),
              onChange: (e3) => void onUpdateSettings({ preserveFilename: e3.target.checked })
            }
          ),
          /* @__PURE__ */ a3("span", { class: "dt-switch-track" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u52A8\u6001\u591A\u8DEF\u5E76\u53D1\u8C03\u5EA6\uFF08\u81EA\u52A8\u62A2\u5360\u6162\u5206\u7247\uFF09" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u67D0\u901A\u9053\u53D8\u6162\u65F6\u81EA\u52A8\u89E6\u53D1\u5BF9\u51B2\u91CD\u8BD5\uFF0C\u4FDD\u8BC1\u5927\u6587\u4EF6\u5C3E\u901F\u7A33\u5B9A" })
        ] }),
        /* @__PURE__ */ a3("label", { class: "dt-switch", children: [
          /* @__PURE__ */ a3(
            "input",
            {
              type: "checkbox",
              checked: config?.dynamicScheduling !== false,
              onChange: (e3) => void onUpdateSettings({ dynamicScheduling: e3.target.checked })
            }
          ),
          /* @__PURE__ */ a3("span", { class: "dt-switch-track" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u5C0F\u6587\u4EF6\u5FAE\u5305\u88F9\u9AD8\u901F\u6253\u5305\uFF08FGMB\uFF09" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u6279\u91CF\u4E0A\u4F20\u96F6\u788E\u6587\u6863\u6216\u7167\u7247\u65F6\u81EA\u52A8\u6253\u5305\u76F4\u901A\u3001\u5230\u8FBE\u7FA4\u6656\u540E\u539F\u5730\u89E3\u5305\u8FD8\u539F\u76EE\u5F55" })
        ] }),
        /* @__PURE__ */ a3("label", { class: "dt-switch", children: [
          /* @__PURE__ */ a3(
            "input",
            {
              type: "checkbox",
              checked: config?.enableMicroBundles !== false,
              onChange: (e3) => void onUpdateSettings({ enableMicroBundles: e3.target.checked })
            }
          ),
          /* @__PURE__ */ a3("span", { class: "dt-switch-track" })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "setting-row", style: { borderBottom: "none", paddingBottom: 0 }, children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "setting-title", children: "\u5173\u95ED\u4E3B\u7A97\u53E3\u65F6\u6700\u5C0F\u5316\u5230\u7CFB\u7EDF\u6258\u76D8" }),
          /* @__PURE__ */ a3("div", { class: "setting-desc", children: "\u540E\u53F0\u5B88\u62A4\u8FDB\u7A0B\u7EE7\u7EED\u4FDD\u6301\u9AD8\u901F\u4F20\u8F93\u4E0E\u8BBE\u5907\u5728\u7EBF\u5FC3\u8DF3" })
        ] }),
        /* @__PURE__ */ a3("label", { class: "dt-switch", children: [
          /* @__PURE__ */ a3(
            "input",
            {
              type: "checkbox",
              checked: config?.minimizeToTray !== false,
              onChange: (e3) => void onUpdateSettings({ minimizeToTray: e3.target.checked })
            }
          ),
          /* @__PURE__ */ a3("span", { class: "dt-switch-track" })
        ] })
      ] })
    ] }),
    /* @__PURE__ */ a3("div", { class: "panel-card dt-settings-group", children: [
      /* @__PURE__ */ a3("div", { class: "dt-settings-group-title", children: "\u754C\u9762\u5916\u89C2\u4E3B\u9898" }),
      /* @__PURE__ */ a3("div", { class: "dt-theme-grid", children: THEME_CARDS.map((item) => {
        const active = theme === item.id;
        return /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `dt-theme-card ${active ? "is-active" : ""}`,
            onClick: () => onThemeChange(item.id),
            children: [
              /* @__PURE__ */ a3("div", { class: "dt-theme-preview", style: { background: item.bg }, children: [
                /* @__PURE__ */ a3("span", { class: "dt-theme-preview-bar", style: { background: item.card } }),
                /* @__PURE__ */ a3("span", { class: "dt-theme-preview-dot", style: { background: item.accent } })
              ] }),
              /* @__PURE__ */ a3("div", { class: "dt-theme-info", children: [
                /* @__PURE__ */ a3("strong", { children: item.name }),
                /* @__PURE__ */ a3("span", { children: item.desc })
              ] }),
              active && /* @__PURE__ */ a3("span", { class: "dt-theme-check", children: "\u2713" })
            ]
          },
          item.id
        );
      }) })
    ] }),
    /* @__PURE__ */ a3("div", { class: "panel-card dt-settings-group", children: [
      /* @__PURE__ */ a3("div", { class: "dt-settings-group-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("div", { class: "dt-settings-group-title", style: { marginBottom: "2px" }, children: "\u8BBE\u5907\u7ED1\u5B9A\u4E0E\u540E\u53F0\u670D\u52A1\u8BCA\u65AD" }),
          /* @__PURE__ */ a3("div", { class: "cell-sub", children: [
            "fognasd v",
            health?.version || "0.1.0",
            " (",
            health?.buildHash || "dev",
            ") \xB7 PID ",
            health?.pid ?? "--",
            " \xB7 \u8FD0\u884C",
            " ",
            formatUptime(health?.uptimeSec)
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", flexWrap: "wrap" }, children: [
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: onOpenAddDevice, children: "\u7ED1\u5B9A / \u5207\u6362\u8BBE\u5907" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: handleCopyDiag, children: "\u590D\u5236\u8BCA\u65AD" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "dv-pill-outline", onClick: () => setShowLogs((v3) => !v3), children: showLogs ? "\u6536\u8D77\u65E5\u5FD7" : `\u5B9E\u65F6\u65E5\u5FD7 (${logs.length})` })
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dt-diag-grid", children: [
        /* @__PURE__ */ a3("div", { class: "dt-diag-cell", children: [
          /* @__PURE__ */ a3("span", { class: "dt-diag-label", children: "\u63A7\u5236\u9762\u5730\u5740" }),
          /* @__PURE__ */ a3("code", { class: "dt-diag-val", children: health?.controlUrl || "--" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-diag-cell", children: [
          /* @__PURE__ */ a3("span", { class: "dt-diag-label", children: "\u8BBE\u5907\u8282\u70B9 ID" }),
          /* @__PURE__ */ a3("code", { class: "dt-diag-val", children: health?.nodeId || "\u672A\u7ED1\u5B9A" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-diag-cell", children: [
          /* @__PURE__ */ a3("span", { class: "dt-diag-label", children: "\u672C\u5730\u670D\u52A1\u7AEF\u53E3" }),
          /* @__PURE__ */ a3("code", { class: "dt-diag-val", children: [
            "127.0.0.1:",
            health?.port ?? 14510
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "dt-diag-cell", children: [
          /* @__PURE__ */ a3("span", { class: "dt-diag-label", children: "\u5FC3\u8DF3\u5065\u5EB7" }),
          /* @__PURE__ */ a3("span", { class: "dt-diag-val", style: { color: health?.lastHeartbeatError ? "var(--st-warn)" : "var(--st-ok)" }, children: health?.lastHeartbeatError ? `\u5F02\u5E38\uFF1A${health.lastHeartbeatError}` : `\u6B63\u5E38 (${health?.lastHeartbeatAt?.slice(11, 19) || "--"})` })
        ] })
      ] }),
      showLogs && /* @__PURE__ */ a3("div", { class: "dt-logs-panel", children: [
        /* @__PURE__ */ a3("div", { class: "dt-logs-toolbar", children: [
          /* @__PURE__ */ a3("div", { class: "dt-filter-pills", children: ["all", "info", "warn", "error"].map((lvl) => /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: `dt-filter-pill ${logLevelFilter === lvl ? "is-active" : ""}`,
              onClick: () => setLogLevelFilter(lvl),
              children: lvl === "all" ? "\u5168\u90E8" : lvl.toUpperCase()
            },
            lvl
          )) }),
          /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px" }, children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "btn-ghost-xs", onClick: onRestartDaemon, children: "\u91CD\u542F\u540E\u53F0\u670D\u52A1" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "btn-danger-ghost", onClick: onShutdownAndQuit, children: "\u5F7B\u5E95\u9000\u51FA" })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "log-box", style: { padding: "8px 10px", border: "1px solid var(--border)", borderRadius: "9px" }, children: filteredLogs.length === 0 ? /* @__PURE__ */ a3("div", { class: "cell-sub", style: { padding: "12px 0", textAlign: "center" }, children: "\u5F53\u524D\u7EA7\u522B\u6682\u65E0\u65E5\u5FD7\u8BB0\u5F55" }) : filteredLogs.map((entry) => /* @__PURE__ */ a3("div", { class: `log-line level-${entry.level}`, children: [
          /* @__PURE__ */ a3("span", { class: "log-time", children: entry.at.slice(11, 19) }),
          /* @__PURE__ */ a3("span", { class: "log-scope", children: [
            "[",
            entry.scope,
            "]"
          ] }),
          /* @__PURE__ */ a3("span", { class: "log-msg", children: entry.message })
        ] }, entry.id)) })
      ] })
    ] })
  ] });
}

// src/desktop/renderer/TransfersView.tsx
function safeHost(urlStr) {
  if (!urlStr) return "";
  try {
    return new URL(urlStr).host;
  } catch {
    return urlStr.slice(0, 32);
  }
}
function formatStorageGb4(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  if (gb >= 1024) return `${(gb / 1024).toFixed(2)} TB`;
  return `${gb.toFixed(gb < 100 ? 1 : 0)} GB`;
}
function formatClockTime(iso) {
  const d3 = new Date(iso);
  if (Number.isNaN(d3.getTime())) return iso.slice(11, 16);
  return `${String(d3.getHours()).padStart(2, "0")}:${String(d3.getMinutes()).padStart(2, "0")}`;
}
function formatDateGroupLabel(iso) {
  const d3 = new Date(iso);
  if (Number.isNaN(d3.getTime())) {
    const fallback = iso.slice(0, 10) || "\u8F83\u65E9";
    return { key: fallback, label: fallback };
  }
  const now = /* @__PURE__ */ new Date();
  const startOfDay = (x2) => new Date(x2.getFullYear(), x2.getMonth(), x2.getDate()).getTime();
  const diffDays = Math.round((startOfDay(now) - startOfDay(d3)) / 864e5);
  const y3 = d3.getFullYear();
  const m3 = d3.getMonth() + 1;
  const day = d3.getDate();
  const key = `${y3}-${String(m3).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
  if (diffDays === 0) return { key, label: "\u4ECA\u5929" };
  if (diffDays === 1) return { key, label: "\u6628\u5929" };
  if (y3 === now.getFullYear()) return { key, label: `${m3} \u6708 ${day} \u65E5` };
  return { key, label: `${y3} \u5E74 ${m3} \u6708 ${day} \u65E5` };
}
function TransfersView({
  health,
  outputDir,
  defaultTargetDevice,
  visibleDriveFiles,
  activeTransfers,
  history,
  isMac,
  onPollNow,
  onTogglePause,
  onCancelTransfer,
  onQuickUpload,
  onNavigateDrive,
  onToast
}) {
  const activeUploads = w2(
    () => activeTransfers.filter((t3) => t3.direction === "upload" && !t3.sourceUrl),
    [activeTransfers]
  );
  const activeDownloads = w2(
    () => activeTransfers.filter((t3) => t3.direction !== "upload"),
    [activeTransfers]
  );
  const activeCloudAdds = w2(
    () => activeTransfers.filter((t3) => Boolean(t3.sourceUrl)),
    [activeTransfers]
  );
  const [queueTab, setQueueTab] = d2(() => {
    if (activeUploads.length > 0) return "uploading";
    if (activeDownloads.length > 0) return "downloading";
    if (activeCloudAdds.length > 0) return "cloud_add";
    return "uploading";
  });
  const [completedFilter, setCompletedFilter] = d2("all");
  const [query, setQuery] = d2("");
  const [expandedRowId, setExpandedRowId] = d2(null);
  const [expandedActiveIds, setExpandedActiveIds] = d2(/* @__PURE__ */ new Set());
  const stats = w2(() => {
    const completed = history.filter((h3) => h3.status === "completed");
    const totalBytes = completed.reduce((acc, h3) => acc + (h3.sizeBytes || 0), 0);
    const speeds = completed.filter((h3) => h3.avgMbps > 0).map((h3) => h3.avgMbps);
    const avgMbps = speeds.length > 0 ? speeds.reduce((a4, b2) => a4 + b2, 0) / speeds.length : 0;
    const issues = history.filter((h3) => h3.status !== "completed").length;
    const cloudAdds = history.filter((h3) => Boolean(h3.sourceUrl)).length;
    const activeTotalBytes = activeTransfers.reduce((acc, t3) => acc + Math.max(t3.totalBytes, t3.downloadedBytes), 0);
    const activeDoneBytes = activeTransfers.reduce((acc, t3) => acc + t3.downloadedBytes, 0);
    const activePct = activeTransfers.length > 0 ? activeTotalBytes > 0 ? Math.min(100, Number((activeDoneBytes / activeTotalBytes * 100).toFixed(1))) : Number(
      (activeTransfers.reduce((acc, t3) => acc + t3.progressPct, 0) / activeTransfers.length).toFixed(1)
    ) : 0;
    return {
      completedCount: completed.length,
      totalBytes,
      avgMbps,
      issues,
      cloudAdds,
      activeTotalBytes,
      activeDoneBytes,
      activePct
    };
  }, [history, activeTransfers]);
  const storageOverview = w2(() => {
    const totalGb = defaultTargetDevice.storageTotalGb ?? 0;
    const freeGb = defaultTargetDevice.storageFreeGb ?? 0;
    const usedGb = totalGb > 0 ? Math.max(0, totalGb - freeGb) : 0;
    const usedPct = totalGb > 0 ? Math.min(100, Math.round(usedGb / totalGb * 100)) : 0;
    let videoBytes = 0;
    let docBytes = 0;
    let archiveBytes = 0;
    let otherBytes = 0;
    for (const f4 of visibleDriveFiles) {
      const k2 = inferDriveVisualKind(f4.fileName);
      if (k2 === "video" || k2 === "audio") videoBytes += f4.sizeBytes || 0;
      else if (k2 === "pdf" || k2 === "document" || k2 === "code") docBytes += f4.sizeBytes || 0;
      else if (k2 === "archive") archiveBytes += f4.sizeBytes || 0;
      else otherBytes += f4.sizeBytes || 0;
    }
    const cloudTotalBytes = videoBytes + docBytes + archiveBytes + otherBytes;
    const cloudGb = cloudTotalBytes / 1024 ** 3;
    const segments = [];
    if (totalGb > 0) {
      const systemUsedGb = Math.max(0, usedGb - cloudGb);
      if (videoBytes > 0) {
        segments.push({
          id: "video",
          label: "\u4E91\u76D8\u5F71\u97F3",
          color: "#4285f4",
          pct: Math.max(
            2,
            cloudGb > 0 ? videoBytes / cloudTotalBytes * Math.min(usedPct, Math.max(4, cloudGb / totalGb * 100)) : 0
          ),
          detail: formatBytes(videoBytes)
        });
      }
      if (docBytes + archiveBytes + otherBytes > 0) {
        const restCloudBytes = docBytes + archiveBytes + otherBytes;
        segments.push({
          id: "docs",
          label: "\u6587\u6863\u4E0E\u5F52\u6863",
          color: "#34a853",
          pct: Math.max(1.2, restCloudBytes / Math.max(1, cloudTotalBytes) * 2.5),
          detail: formatBytes(restCloudBytes)
        });
      }
      const allocatedCloudPct = segments.reduce((a4, s3) => a4 + s3.pct, 0);
      const nasOtherPct = Math.max(0, usedPct - allocatedCloudPct);
      if (nasOtherPct > 0.5) {
        segments.push({
          id: "nas-other",
          label: "NAS \u5DF2\u6709\u6570\u636E",
          color: "#fbbc04",
          pct: nasOtherPct,
          detail: formatStorageGb4(systemUsedGb)
        });
      }
    } else if (cloudTotalBytes > 0) {
      if (videoBytes > 0) {
        segments.push({
          id: "video",
          label: "\u4E91\u76D8\u5F71\u97F3",
          color: "#4285f4",
          pct: Math.max(2, videoBytes / cloudTotalBytes * 100),
          detail: formatBytes(videoBytes)
        });
      }
      if (archiveBytes > 0) {
        segments.push({
          id: "archive",
          label: "\u538B\u7F29\u5F52\u6863",
          color: "#fbbc04",
          pct: Math.max(2, archiveBytes / cloudTotalBytes * 100),
          detail: formatBytes(archiveBytes)
        });
      }
      if (docBytes + otherBytes > 0) {
        segments.push({
          id: "other",
          label: "\u6587\u6863\u4E0E\u5176\u4ED6",
          color: "#34a853",
          pct: Math.max(2, (docBytes + otherBytes) / cloudTotalBytes * 100),
          detail: formatBytes(docBytes + otherBytes)
        });
      }
    }
    return { totalGb, freeGb, usedGb, usedPct, cloudTotalBytes, segments };
  }, [defaultTargetDevice, visibleDriveFiles]);
  const currentActiveList = w2(() => {
    const base = queueTab === "uploading" ? activeUploads : queueTab === "downloading" ? activeDownloads : queueTab === "cloud_add" ? activeCloudAdds : [];
    const q2 = query.trim().toLowerCase();
    if (!q2) return base;
    return base.filter(
      (item) => item.fileName.toLowerCase().includes(q2) || (item.targetLabel || "").toLowerCase().includes(q2) || (item.sourceUrl || "").toLowerCase().includes(q2)
    );
  }, [queueTab, activeUploads, activeDownloads, activeCloudAdds, query]);
  const filteredHistory = w2(() => {
    const q2 = query.trim().toLowerCase();
    return history.filter((row) => {
      if (completedFilter === "upload" && (row.direction !== "upload" || row.sourceUrl)) return false;
      if (completedFilter === "download" && row.direction === "upload") return false;
      if (completedFilter === "cloud_add" && !row.sourceUrl) return false;
      if (completedFilter === "issues" && row.status === "completed") return false;
      if (!q2) return true;
      return row.fileName.toLowerCase().includes(q2) || (row.targetLabel || "").toLowerCase().includes(q2) || (row.sourceUrl || "").toLowerCase().includes(q2);
    });
  }, [history, completedFilter, query]);
  const groupedHistory = w2(() => {
    const groups = [];
    const byKey = /* @__PURE__ */ new Map();
    for (const row of filteredHistory) {
      const { key, label } = formatDateGroupLabel(row.completedAt);
      let grp = byKey.get(key);
      if (!grp) {
        grp = { key, label, items: [] };
        byKey.set(key, grp);
        groups.push(grp);
      }
      grp.items.push(row);
    }
    return groups;
  }, [filteredHistory]);
  const isActive = activeTransfers.length > 0;
  const isPaused = Boolean(health?.paused);
  const toggleActiveDetails = (planId) => {
    setExpandedActiveIds((prev) => {
      const next = new Set(prev);
      if (next.has(planId)) next.delete(planId);
      else next.add(planId);
      return next;
    });
  };
  const handleCopyHash = (hash) => {
    window.fognasDesktop.writeClipboard(hash);
    onToast("ok", "\u5DF2\u590D\u5236 SHA-256 \u6821\u9A8C\u6307\u7EB9");
  };
  return /* @__PURE__ */ a3("section", { class: "g1-stage", children: [
    /* @__PURE__ */ a3("div", { class: "g1-hero-card", children: [
      /* @__PURE__ */ a3("div", { class: "g1-hero-top", children: [
        /* @__PURE__ */ a3("div", { class: "g1-status-lead", children: [
          /* @__PURE__ */ a3("div", { class: `g1-status-ring ${isActive ? "is-syncing" : isPaused ? "is-paused" : "is-ok"}`, children: isActive ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "2.1", children: /* @__PURE__ */ a3("path", { d: "M21 12a9 9 0 0 1-15.4 6.36L3 16M3 12a9 9 0 0 1 15.4-6.36L21 8", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) : isPaused ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "20", height: "20", fill: "currentColor", children: [
            /* @__PURE__ */ a3("rect", { x: "6.5", y: "5", width: "4", height: "14", rx: "1.2" }),
            /* @__PURE__ */ a3("rect", { x: "13.5", y: "5", width: "4", height: "14", rx: "1.2" })
          ] }) : /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "22", height: "22", fill: "none", stroke: "currentColor", "stroke-width": "2.4", children: /* @__PURE__ */ a3("path", { d: "M5 13l4.2 4.2L19 7.5", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) }),
          /* @__PURE__ */ a3("div", { class: "g1-status-copy", children: [
            /* @__PURE__ */ a3("div", { class: "g1-status-title-row", children: [
              /* @__PURE__ */ a3("h1", { class: "g1-status-title", children: isActive ? `\u6B63\u5728\u52A0\u901F\u4F20\u8F93 ${activeTransfers.length} \u4E2A\u6587\u4EF6` : isPaused ? "\u4F20\u8F93\u961F\u5217\u5DF2\u6682\u505C" : "\u6240\u6709\u6587\u4EF6\u5747\u5DF2\u540C\u6B65" }),
              isActive && health && /* @__PURE__ */ a3("span", { class: "g1-speed-pill", children: [
                health.aggregateSpeedMbps.toFixed(1),
                " Mbps"
              ] })
            ] }),
            /* @__PURE__ */ a3("p", { class: "g1-status-sub", children: isActive ? `\u591A\u901A\u9053\u5E76\u53D1\u5F15\u64CE\u8FD0\u884C\u4E2D \xB7 \u9ED8\u8BA4\u5B58\u5165 ${defaultTargetDevice.name}` : `\u5F53\u524D\u65E0\u8FDB\u884C\u4E2D\u4EFB\u52A1 \xB7 \u5386\u53F2\u5DF2\u5B8C\u6210 ${stats.completedCount} \u4E2A\u6587\u4EF6\uFF08${formatBytes(stats.totalBytes)}\uFF09` })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "g1-hero-actions", children: [
          /* @__PURE__ */ a3("button", { type: "button", class: "g1-btn-primary", onClick: onQuickUpload, children: [
            /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "15", height: "15", fill: "none", stroke: "currentColor", "stroke-width": "2.2", children: /* @__PURE__ */ a3("path", { d: "M12 16V4m0 0L7.5 8.5M12 4l4.5 4.5M4 20h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }),
            "\u4E0A\u4F20\u6587\u4EF6"
          ] }),
          /* @__PURE__ */ a3("button", { type: "button", class: "g1-btn-tonal", onClick: onTogglePause, children: isPaused ? "\u6062\u590D\u4F20\u8F93" : "\u6682\u505C\u961F\u5217" }),
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "g1-icon-btn",
              title: "\u5237\u65B0\u540C\u6B65\u961F\u5217",
              "aria-label": "\u5237\u65B0\u540C\u6B65\u961F\u5217",
              disabled: !health?.configured,
              onClick: onPollNow,
              children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "2", children: /* @__PURE__ */ a3("path", { d: "M21 12a9 9 0 1 1-2.64-6.36M21 3v6h-6", "stroke-linecap": "round", "stroke-linejoin": "round" }) })
            }
          )
        ] })
      ] }),
      /* @__PURE__ */ a3("div", { class: "g1-queue-progress-box", children: [
        /* @__PURE__ */ a3("div", { class: "g1-queue-progress-head", children: [
          /* @__PURE__ */ a3("span", { class: "g1-queue-progress-label", children: isActive ? `\u5F53\u524D\u961F\u5217\u603B\u8FDB\u5EA6 \xB7 ${formatBytes(stats.activeDoneBytes)} / ${formatBytes(stats.activeTotalBytes)}\uFF08${activeTransfers.length} \u4E2A\u8FDB\u884C\u4E2D\uFF09` : isPaused ? "\u5F53\u524D\u4F20\u8F93\u961F\u5217\u5DF2\u6682\u505C \xB7 \u6062\u590D\u540E\u81EA\u52A8\u7EED\u4F20" : "\u5F53\u524D\u4F20\u8F93\u961F\u5217\u7A7A\u95F2 \xB7 \u6682\u65E0\u8FDB\u884C\u4E2D\u7684\u4E0A\u4F20\u6216\u4E0B\u8F7D\u4EFB\u52A1" }),
          /* @__PURE__ */ a3("span", { class: `g1-queue-progress-pct ${isActive ? "is-active" : isPaused ? "is-paused" : "is-idle"}`, children: isActive ? `${stats.activePct}%` : "0%" })
        ] }),
        /* @__PURE__ */ a3(
          "div",
          {
            class: "g1-queue-progress-track",
            role: "progressbar",
            "aria-valuenow": isActive ? stats.activePct : 0,
            "aria-valuemin": 0,
            "aria-valuemax": 100,
            children: /* @__PURE__ */ a3(
              "div",
              {
                class: `g1-queue-progress-fill ${isActive ? "is-active" : isPaused ? "is-paused" : "is-idle"}`,
                style: { width: `${isActive ? Math.max(2, stats.activePct) : 0}%` }
              }
            )
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "g1-storage-block", children: [
        /* @__PURE__ */ a3("div", { class: "g1-storage-head", children: [
          /* @__PURE__ */ a3("span", { class: "g1-storage-headline", children: [
            /* @__PURE__ */ a3("strong", { children: defaultTargetDevice.name }),
            storageOverview.totalGb > 0 ? /* @__PURE__ */ a3($, { children: [
              " ",
              "\u5DF2\u4F7F\u7528 ",
              formatStorageGb4(storageOverview.usedGb),
              " / \u5171 ",
              formatStorageGb4(storageOverview.totalGb)
            ] }) : /* @__PURE__ */ a3($, { children: [
              " \xB7 FogNAS \u4E91\u76D8\u5DF2\u5B58 ",
              formatBytes(storageOverview.cloudTotalBytes)
            ] })
          ] }),
          /* @__PURE__ */ a3("span", { class: "g1-storage-free", children: storageOverview.totalGb > 0 ? `\u5269\u4F59\u53EF\u7528 ${formatStorageGb4(storageOverview.freeGb)} (${100 - storageOverview.usedPct}%)` : "\u591A\u901A\u9053\u81EA\u52A8\u52A0\u901F" })
        ] }),
        /* @__PURE__ */ a3("div", { class: "g1-storage-track", role: "img", "aria-label": "\u5B58\u50A8\u7A7A\u95F4\u5206\u5E03\u6761", children: storageOverview.segments.map((seg) => /* @__PURE__ */ a3(
          "div",
          {
            class: "g1-storage-seg",
            style: { width: `${seg.pct}%`, background: seg.color },
            title: `${seg.label}\uFF1A${seg.detail}`
          },
          seg.id
        )) }),
        /* @__PURE__ */ a3("div", { class: "g1-storage-foot", children: [
          /* @__PURE__ */ a3("div", { class: "g1-legend-row", children: storageOverview.segments.map((seg) => /* @__PURE__ */ a3("span", { class: "g1-legend-item", children: [
            /* @__PURE__ */ a3("span", { class: "g1-legend-dot", style: { background: seg.color } }),
            /* @__PURE__ */ a3("span", { children: seg.label }),
            /* @__PURE__ */ a3("strong", { children: seg.detail })
          ] }, seg.id)) }),
          outputDir && /* @__PURE__ */ a3("div", { class: "g1-output-link-wrap", children: [
            /* @__PURE__ */ a3("span", { class: "g1-output-label", title: outputDir, children: [
              "\u672C\u673A\u63A5\u6536\u76EE\u5F55\uFF1A",
              outputDir.split(/[/\\]+/).slice(-2).join("\\")
            ] }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "g1-text-btn",
                onClick: () => void window.fognasDesktop.revealPath(outputDir),
                children: isMac ? "\u5728 Finder \u4E2D\u6253\u5F00" : "\u6253\u5F00\u76EE\u5F55"
              }
            )
          ] })
        ] })
      ] })
    ] }),
    /* @__PURE__ */ a3("section", { class: "g1-section", children: [
      /* @__PURE__ */ a3("div", { class: "g1-activity-toolbar", children: [
        /* @__PURE__ */ a3("div", { class: "g1-tabs", role: "tablist", "aria-label": "\u4F20\u8F93\u961F\u5217\u5206\u7C7B", children: [
          ["uploading", "\u6B63\u5728\u4E0A\u4F20", activeUploads.length],
          ["downloading", "\u6B63\u5728\u4E0B\u8F7D", activeDownloads.length],
          ["cloud_add", "\u4E91\u6DFB\u52A0", activeCloudAdds.length],
          ["completed", "\u5DF2\u5B8C\u6210", history.length]
        ].map(([id, label, count]) => /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            role: "tab",
            "aria-selected": queueTab === id,
            class: `g1-tab-btn ${queueTab === id ? "is-active" : ""}`,
            onClick: () => setQueueTab(id),
            children: [
              /* @__PURE__ */ a3("span", { children: label }),
              count > 0 && /* @__PURE__ */ a3("span", { class: "g1-tab-count", children: count })
            ]
          },
          id
        )) }),
        /* @__PURE__ */ a3("div", { class: "g1-search-box", children: [
          /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "2", children: [
            /* @__PURE__ */ a3("circle", { cx: "11", cy: "11", r: "7" }),
            /* @__PURE__ */ a3("path", { d: "M20 20l-3.5-3.5", "stroke-linecap": "round" })
          ] }),
          /* @__PURE__ */ a3(
            "input",
            {
              placeholder: queueTab === "completed" ? "\u641C\u7D22\u5DF2\u5B8C\u6210\u8BB0\u5F55\u2026" : "\u7B5B\u9009\u5F53\u524D\u4EFB\u52A1\u2026",
              value: query,
              onInput: (e3) => setQuery(e3.target.value)
            }
          ),
          query && /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "g1-search-clear",
              "aria-label": "\u6E05\u7A7A\u641C\u7D22",
              onClick: () => setQuery(""),
              children: "\u2715"
            }
          )
        ] })
      ] }),
      queueTab !== "completed" ? currentActiveList.length === 0 ? /* @__PURE__ */ a3("div", { class: "g1-empty-card", children: [
        /* @__PURE__ */ a3("div", { class: "g1-empty-icon", "aria-hidden": "true", children: queueTab === "uploading" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "26", height: "26", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M12 16V5m0 0L7.5 9.5M12 5l4.5 4.5M4 19h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) : queueTab === "downloading" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "26", height: "26", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M12 4v11m0 0l-4.5-4.5M12 15l4.5-4.5M4 19h16", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) : /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "26", height: "26", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M18 10h-1.26A6 6 0 1 0 7 16h11a4 4 0 0 0 0-8z", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) }),
        /* @__PURE__ */ a3("div", { class: "g1-empty-title", children: query.trim() ? "\u672A\u5339\u914D\u5230\u8FDB\u884C\u4E2D\u7684\u4EFB\u52A1" : queueTab === "uploading" ? "\u5F53\u524D\u6CA1\u6709\u6B63\u5728\u4E0A\u4F20\u7684\u4EFB\u52A1" : queueTab === "downloading" ? "\u5F53\u524D\u6CA1\u6709\u6B63\u5728\u4E0B\u8F7D\u7684\u4EFB\u52A1" : "\u5F53\u524D\u6CA1\u6709\u6B63\u5728\u62C9\u53D6\u7684\u4E91\u6DFB\u52A0\u4EFB\u52A1" }),
        /* @__PURE__ */ a3("div", { class: "g1-empty-sub", children: queueTab === "uploading" ? `\u65B0\u4E0A\u4F20\u7684\u6587\u4EF6\u4F1A\u5728\u6B64\u5B9E\u65F6\u663E\u793A\u591A\u8DEF\u8FDB\u5EA6\u6761\uFF0C\u5B8C\u6210\u540E\u81EA\u52A8\u5F52\u5165\u300C\u5DF2\u5B8C\u6210\u300D\u5E76\u76F4\u5B58 ${defaultTargetDevice.name}\u3002` : queueTab === "downloading" ? "\u5728\u300C\u6211\u7684\u4E91\u76D8\u300D\u70B9\u51FB\u4EFB\u610F\u6587\u4EF6\u6216\u6587\u4EF6\u5939\u9AD8\u901F\u4E0B\u8F7D\u65F6\uFF0C\u5C06\u5728\u6B64\u5B9E\u65F6\u663E\u793A IDM \u591A\u6BB5\u5E76\u53D1\u8FDB\u5EA6\u3002" : "\u5728\u300C\u6211\u7684\u4E91\u76D8 \u2192 \u4E91\u6DFB\u52A0\u300D\u63D0\u4EA4 HTTP / HTTPS \u76F4\u94FE\u540E\uFF0C\u8FDC\u7A0B\u62C9\u53D6\u4E0E\u5165\u5E93\u8FDB\u5EA6\u4F1A\u5B9E\u65F6\u663E\u793A\u5728\u8FD9\u91CC\u3002" }),
        /* @__PURE__ */ a3("div", { style: { display: "flex", gap: "8px", marginTop: "8px" }, children: [
          queueTab === "uploading" ? /* @__PURE__ */ a3("button", { type: "button", class: "g1-btn-primary", onClick: onQuickUpload, children: "\u4E0A\u4F20\u6587\u4EF6\u5230 NAS" }) : /* @__PURE__ */ a3("button", { type: "button", class: "g1-btn-primary", onClick: onNavigateDrive, children: "\u524D\u5F80\u6211\u7684\u4E91\u76D8" }),
          history.length > 0 && /* @__PURE__ */ a3("button", { type: "button", class: "g1-btn-tonal", onClick: () => setQueueTab("completed"), children: [
            "\u67E5\u770B\u5DF2\u5B8C\u6210 (",
            history.length,
            ")"
          ] })
        ] })
      ] }) : /* @__PURE__ */ a3("div", { class: "g1-card-group", children: currentActiveList.map((item, idx) => {
        const showLanes = idx === 0 ? !expandedActiveIds.has(item.planId) : expandedActiveIds.has(item.planId);
        const statusText = item.status === "queued" ? "\u7B49\u5F85\u6392\u961F\u2026" : item.status === "fetching_url" ? `\u4E91\u6DFB\u52A0\u62C9\u53D6 (${safeHost(item.sourceUrl)}) \xB7 \u5269\u4F59 ${formatEta(item.etaSeconds)}` : item.status === "waiting_space" ? "\u7B49\u5F85 NAS \u843D\u76D8\u91CA\u653E\u7A7A\u95F4\u2026" : item.status === "hashing" ? "SHA-256 \u6821\u9A8C\u8BA1\u7B97\u4E2D\u2026" : item.status === "verifying" ? "\u5B8C\u6574\u6027\u6821\u9A8C\u843D\u76D8\u4E2D\u2026" : `${item.speedMbps.toFixed(1)} Mbps \xB7 \u5269\u4F59 ${formatEta(item.etaSeconds)}`;
        return /* @__PURE__ */ a3("div", { class: "g1-active-row", children: [
          /* @__PURE__ */ a3("div", { class: "g1-active-main", children: [
            /* @__PURE__ */ a3("div", { class: "g1-row-icon-wrap", children: [
              /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(item.fileName), size: 36 }),
              /* @__PURE__ */ a3("span", { class: "g1-corner-badge is-syncing", title: "\u4F20\u8F93\u4E2D", children: item.sourceUrl ? "\u2601" : item.direction === "upload" ? "\u2191" : "\u2193" })
            ] }),
            /* @__PURE__ */ a3("div", { class: "g1-active-body", children: [
              /* @__PURE__ */ a3("div", { class: "g1-active-title-row", children: [
                /* @__PURE__ */ a3("span", { class: "g1-row-filename", title: item.fileName, children: item.fileName }),
                /* @__PURE__ */ a3("span", { class: "g1-active-pct", children: [
                  item.progressPct.toFixed(1),
                  "%"
                ] })
              ] }),
              /* @__PURE__ */ a3("div", { class: "g1-progress-track", children: /* @__PURE__ */ a3("div", { class: "g1-progress-fill", style: { width: `${Math.max(2, item.progressPct)}%` } }) }),
              /* @__PURE__ */ a3("div", { class: "g1-active-meta-row", children: [
                /* @__PURE__ */ a3("span", { children: [
                  formatBytes(item.downloadedBytes),
                  " / ",
                  formatBytes(item.totalBytes),
                  " \xB7",
                  " ",
                  item.direction === "upload" ? `\u5B58\u5165 ${item.targetLabel || defaultTargetDevice.name}` : "\u4E0B\u8F7D\u81F3\u672C\u673A",
                  " ",
                  "\xB7 ",
                  statusText
                ] }),
                /* @__PURE__ */ a3(
                  "button",
                  {
                    type: "button",
                    class: "g1-text-btn",
                    onClick: () => toggleActiveDetails(item.planId),
                    children: showLanes ? "\u6536\u8D77\u5206\u6BB5\u8BE6\u60C5 \u25B4" : "\u67E5\u770B\u5206\u6BB5\u8BE6\u60C5 \u25BE"
                  }
                )
              ] })
            ] }),
            /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: "g1-cancel-btn",
                title: "\u4E2D\u6B62\u8BE5\u4F20\u8F93",
                onClick: () => onCancelTransfer(item.planId),
                children: "\u4E2D\u6B62"
              }
            )
          ] }),
          showLanes && /* @__PURE__ */ a3("div", { class: "g1-active-lanes", children: /* @__PURE__ */ a3(
            LedStrip,
            {
              chunks: item.chunks,
              providers: item.providers,
              progressPct: item.progressPct,
              totalBytes: item.totalBytes,
              downloadedBytes: item.downloadedBytes
            }
          ) })
        ] }, item.planId);
      }) }) : (
        /* ---------- COMPLETED HISTORY TAB (已完成) ---------- */
        /* @__PURE__ */ a3($, { children: [
          /* @__PURE__ */ a3("div", { class: "g1-subfilter-row", children: [
            /* @__PURE__ */ a3("div", { class: "dt-filter-pills", role: "group", "aria-label": "\u5DF2\u5B8C\u6210\u7C7B\u578B\u7B5B\u9009", children: [
              ["all", `\u5168\u90E8 (${history.length})`],
              ["upload", "\u4E0A\u4F20"],
              ["download", "\u4E0B\u8F7D"],
              ["cloud_add", `\u4E91\u6DFB\u52A0${stats.cloudAdds > 0 ? ` (${stats.cloudAdds})` : ""}`],
              ["issues", `\u9700\u8981\u6CE8\u610F${stats.issues > 0 ? ` (${stats.issues})` : ""}`]
            ].map(([id, label]) => /* @__PURE__ */ a3(
              "button",
              {
                type: "button",
                class: `dt-filter-pill ${completedFilter === id ? "is-active" : ""}`,
                onClick: () => setCompletedFilter(id),
                children: label
              },
              id
            )) }),
            /* @__PURE__ */ a3("span", { class: "g1-section-note", children: [
              "\u7D2F\u8BA1\u5DF2\u5B8C\u6210 ",
              stats.completedCount,
              " \u9879 \xB7 \u5747\u901F ",
              stats.avgMbps.toFixed(1),
              " Mbps"
            ] })
          ] }),
          groupedHistory.length === 0 ? /* @__PURE__ */ a3("div", { class: "g1-empty-card", children: [
            /* @__PURE__ */ a3("div", { class: "g1-empty-title", children: history.length === 0 ? "\u8FD8\u6CA1\u6709\u5DF2\u5B8C\u6210\u7684\u4F20\u8F93\u8BB0\u5F55" : "\u5F53\u524D\u7B5B\u9009\u6761\u4EF6\u4E0B\u6682\u65E0\u8BB0\u5F55" }),
            /* @__PURE__ */ a3("div", { class: "g1-empty-sub", children: history.length === 0 ? "\u5B8C\u6210\u7684\u4E0A\u4F20\u3001\u4E0B\u8F7D\u548C\u4E91\u6DFB\u52A0\u8BB0\u5F55\u4F1A\u6309\u65E5\u671F\u5F52\u6863\u5728\u8FD9\u91CC\u3002" : "\u5C1D\u8BD5\u5207\u6362\u4E0A\u65B9\u7B5B\u9009\u6761\u4EF6\u6216\u6E05\u7A7A\u641C\u7D22\u5173\u952E\u8BCD\u3002" })
          ] }) : /* @__PURE__ */ a3("div", { class: "g1-timeline", children: groupedHistory.map((group) => /* @__PURE__ */ a3("div", { class: "g1-day-group", children: [
            /* @__PURE__ */ a3("div", { class: "g1-day-label", children: [
              /* @__PURE__ */ a3("span", { children: group.label }),
              /* @__PURE__ */ a3("span", { class: "g1-day-count", children: [
                group.items.length,
                " \u9879"
              ] })
            ] }),
            /* @__PURE__ */ a3("div", { class: "g1-card-group", children: group.items.map((row) => {
              const expanded = expandedRowId === row.planId;
              const lanes = Object.entries(row.providersUsed || {});
              const laneCount = lanes.length || 1;
              const directionText = row.sourceUrl ? `\u4E91\u6DFB\u52A0 \u2192 ${row.targetLabel || defaultTargetDevice.name}` : row.direction === "upload" ? `\u5DF2\u4E0A\u4F20\u81F3 ${row.targetLabel || defaultTargetDevice.name}` : "\u5DF2\u4E0B\u8F7D\u81F3\u672C\u673A";
              return /* @__PURE__ */ a3("div", { class: `g1-activity-item ${expanded ? "is-expanded" : ""}`, children: [
                /* @__PURE__ */ a3(
                  "div",
                  {
                    class: "g1-activity-row",
                    onClick: () => setExpandedRowId(expanded ? null : row.planId),
                    children: [
                      /* @__PURE__ */ a3("div", { class: "g1-row-icon-wrap", children: [
                        /* @__PURE__ */ a3(DriveItemIcon, { kind: inferDriveVisualKind(row.fileName), size: 34 }),
                        /* @__PURE__ */ a3(
                          "span",
                          {
                            class: `g1-corner-badge ${row.status === "completed" ? "is-ok" : row.status === "cancelled" ? "is-idle" : "is-err"}`,
                            title: row.status === "completed" ? "SHA-256 \u6821\u9A8C\u901A\u8FC7" : row.status === "cancelled" ? "\u5DF2\u4E2D\u6B62" : "\u4F20\u8F93\u5931\u8D25",
                            children: row.status === "completed" ? "\u2713" : row.status === "cancelled" ? "\u2212" : "!"
                          }
                        )
                      ] }),
                      /* @__PURE__ */ a3("div", { class: "g1-row-main", children: [
                        /* @__PURE__ */ a3("div", { class: "g1-row-title-line", children: [
                          /* @__PURE__ */ a3("span", { class: "g1-row-filename", title: row.fileName, children: row.fileName }),
                          /* @__PURE__ */ a3(
                            "span",
                            {
                              class: `g1-soft-tag ${row.sourceUrl ? "is-cloud" : row.direction === "upload" ? "is-up" : "is-down"}`,
                              children: directionText
                            }
                          )
                        ] }),
                        /* @__PURE__ */ a3("div", { class: "g1-row-meta-line", children: [
                          /* @__PURE__ */ a3("span", { children: formatBytes(row.sizeBytes) }),
                          row.avgMbps > 0 && /* @__PURE__ */ a3("span", { children: [
                            "\xB7 ",
                            row.avgMbps.toFixed(1),
                            " Mbps"
                          ] }),
                          row.durationMs > 0 && /* @__PURE__ */ a3("span", { children: [
                            "\xB7 ",
                            (row.durationMs / 1e3).toFixed(1),
                            " \u79D2"
                          ] }),
                          row.status === "completed" && /* @__PURE__ */ a3("span", { children: [
                            "\xB7 ",
                            laneCount,
                            " \u8DEF\u5E76\u53D1"
                          ] }),
                          /* @__PURE__ */ a3("span", { children: [
                            "\xB7 ",
                            formatClockTime(row.completedAt)
                          ] }),
                          row.status !== "completed" && row.errorMessage && /* @__PURE__ */ a3("span", { class: "g1-row-err-text", children: [
                            "\xB7 ",
                            row.errorMessage
                          ] })
                        ] })
                      ] }),
                      /* @__PURE__ */ a3("div", { class: "g1-row-progress-col", "aria-label": "\u4F20\u8F93\u8FDB\u5EA6", children: [
                        /* @__PURE__ */ a3("div", { class: "g1-row-progress-top", children: [
                          /* @__PURE__ */ a3(
                            "span",
                            {
                              class: `g1-row-progress-status ${row.status === "completed" ? "is-ok" : row.status === "cancelled" ? "is-idle" : "is-err"}`,
                              children: row.status === "completed" ? "SHA-256 \u5DF2\u6821\u9A8C" : row.status === "cancelled" ? "\u5DF2\u4E2D\u6B62" : "\u4F20\u8F93\u5931\u8D25"
                            }
                          ),
                          /* @__PURE__ */ a3("span", { class: "g1-row-progress-pct", children: row.status === "completed" ? "100%" : row.status === "cancelled" ? "\u5DF2\u4E2D\u6B62" : "\u5F02\u5E38" })
                        ] }),
                        /* @__PURE__ */ a3("div", { class: "g1-row-progress-track", children: /* @__PURE__ */ a3(
                          "div",
                          {
                            class: `g1-row-progress-fill ${row.status === "completed" ? "is-ok" : row.status === "cancelled" ? "is-idle" : "is-err"}`,
                            style: {
                              width: row.status === "completed" ? "100%" : row.status === "cancelled" ? "45%" : "100%"
                            }
                          }
                        ) })
                      ] }),
                      /* @__PURE__ */ a3("div", { class: "g1-row-actions", onClick: (e3) => e3.stopPropagation(), children: [
                        row.savedPath && /* @__PURE__ */ a3(
                          "button",
                          {
                            type: "button",
                            class: "g1-row-btn",
                            onClick: () => void window.fognasDesktop.revealPath(row.savedPath),
                            children: isMac ? "Finder \u663E\u793A" : "\u6253\u5F00\u4F4D\u7F6E"
                          }
                        ),
                        /* @__PURE__ */ a3(
                          "button",
                          {
                            type: "button",
                            class: "g1-row-chevron",
                            "aria-label": expanded ? "\u6536\u8D77\u8BE6\u60C5" : "\u5C55\u5F00\u8BE6\u60C5",
                            "aria-expanded": expanded,
                            onClick: () => setExpandedRowId(expanded ? null : row.planId),
                            children: expanded ? "\u25B4" : "\u25BE"
                          }
                        )
                      ] })
                    ]
                  }
                ),
                expanded && /* @__PURE__ */ a3("div", { class: "g1-row-drawer", children: [
                  /* @__PURE__ */ a3("div", { class: "g1-drawer-grid", children: [
                    /* @__PURE__ */ a3("div", { class: "g1-drawer-item", children: [
                      /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "\u72B6\u6001\u4E0E\u5B8C\u6574\u6027" }),
                      /* @__PURE__ */ a3("strong", { class: "g1-drawer-val", children: row.status === "completed" ? "\u5DF2\u5B8C\u6210 \xB7 SHA-256 \u7AEF\u5230\u7AEF\u6821\u9A8C\u4E00\u81F4" : row.status === "cancelled" ? "\u4EFB\u52A1\u5DF2\u624B\u52A8\u4E2D\u6B62" : `\u5931\u8D25\uFF1A${row.errorMessage || "\u672A\u77E5\u539F\u56E0"}` })
                    ] }),
                    /* @__PURE__ */ a3("div", { class: "g1-drawer-item", children: [
                      /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "\u5B8C\u6210\u65F6\u95F4" }),
                      /* @__PURE__ */ a3("strong", { class: "g1-drawer-val", children: row.completedAt.slice(0, 19).replace("T", " ") })
                    ] }),
                    row.savedPath && /* @__PURE__ */ a3("div", { class: "g1-drawer-item is-wide", children: [
                      /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "\u672C\u673A\u6587\u4EF6\u8DEF\u5F84" }),
                      /* @__PURE__ */ a3("code", { class: "g1-drawer-code", children: row.savedPath })
                    ] }),
                    row.sourceUrl && /* @__PURE__ */ a3("div", { class: "g1-drawer-item is-wide", children: [
                      /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "\u4E91\u6DFB\u52A0\u6E90\u94FE\u63A5" }),
                      /* @__PURE__ */ a3("code", { class: "g1-drawer-code", children: row.sourceUrl })
                    ] }),
                    row.contentHash && /* @__PURE__ */ a3("div", { class: "g1-drawer-item is-wide", children: [
                      /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "SHA-256 \u5185\u5BB9\u6307\u7EB9" }),
                      /* @__PURE__ */ a3("div", { class: "g1-drawer-hash-row", children: [
                        /* @__PURE__ */ a3("code", { class: "g1-drawer-code", children: row.contentHash }),
                        /* @__PURE__ */ a3(
                          "button",
                          {
                            type: "button",
                            class: "btn-ghost-xs",
                            onClick: () => handleCopyHash(row.contentHash),
                            children: "\u590D\u5236\u6307\u7EB9"
                          }
                        )
                      ] })
                    ] })
                  ] }),
                  lanes.length > 0 && /* @__PURE__ */ a3("div", { class: "g1-drawer-lanes", children: [
                    /* @__PURE__ */ a3("span", { class: "g1-drawer-label", children: "\u5E76\u53D1\u901A\u9053\u5206\u62C5\uFF1A" }),
                    lanes.map(([lane, chunks]) => /* @__PURE__ */ a3("span", { class: "g1-lane-chip", children: [
                      lane,
                      " \xB7 ",
                      chunks,
                      " \u7247"
                    ] }, lane))
                  ] })
                ] })
              ] }, row.planId);
            }) })
          ] }, group.key)) })
        ] })
      )
    ] })
  ] });
}

// src/desktop/renderer/DesktopApp.tsx
function formatStorageGb5(gb) {
  if (gb === void 0 || !Number.isFinite(gb)) return "--";
  return gb >= 1024 ? `${(gb / 1024).toFixed(2)} TB` : `${gb.toFixed(0)} GB`;
}
function storageUsedPct4(freeGb, totalGb) {
  if (freeGb === void 0 || totalGb === void 0 || totalGb <= 0) return 0;
  return Math.max(0, Math.min(100, Math.round((totalGb - freeGb) / totalGb * 100)));
}
function inferCategory(fileName) {
  const lower = fileName.toLowerCase();
  if (/\.(zip|rar|7z|tar|gz|bin|iso)$/.test(lower)) return "archive";
  if (/\.(mp4|mkv|mov|avi|webm)$/.test(lower)) return "video";
  if (/\.(pdf|doc|docx|xls|xlsx|md|txt|ppt|pptx)$/.test(lower)) return "document";
  return "other";
}
function deviceKindLabel4(kind) {
  if (kind === "nas") return "\u7FA4\u6656 NAS";
  if (kind === "macos") return "macOS";
  if (kind === "windows") return "Windows";
  return "Linux";
}
function DesktopApp() {
  const [state, setState] = d2(null);
  const [tab, setTab] = d2("home");
  const [sidebarCollapsed, setSidebarCollapsed] = d2(() => {
    try {
      return window.localStorage.getItem("fognas.sidebar.collapsed") === "1";
    } catch {
      return false;
    }
  });
  const [sendTargetDevice, setSendTargetDevice] = d2("fs-cn-synology-sa6400");
  const [currentNasPath, setCurrentNasPath] = d2("");
  const [currentDriveFolder, setCurrentDriveFolder] = d2({
    id: null,
    name: null
  });
  const [nativeDragState, setNativeDragState] = d2(null);
  const [dispatchPickerBatch, setDispatchPickerBatch] = d2(null);
  const [dispatchingHash, setDispatchingHash] = d2("");
  const [addDeviceOpen, setAddDeviceOpen] = d2(false);
  const [showAdvancedLogs, setShowAdvancedLogs] = d2(false);
  const [onboardTab, setOnboardTab] = d2("account");
  const [theme, setTheme] = d2("vibe-matte");
  const [platform, setPlatform] = d2("win32");
  const [toast, setToast] = d2(null);
  const [busy, setBusy] = d2(false);
  const [bundleJson, setBundleJson] = d2("");
  const [controlUrl, setControlUrl] = d2("https://v.fogidc.com");
  const [nodeId, setNodeId] = d2("");
  const [nodeToken, setNodeToken] = d2("");
  const [providerCaPem, setProviderCaPem] = d2("");
  const [acctControlUrl, setAcctControlUrl] = d2("https://v.fogidc.com");
  const [acctUser, setAcctUser] = d2("");
  const [acctPass, setAcctPass] = d2("");
  const [acctDeviceName, setAcctDeviceName] = d2("");
  const [acctRegion, setAcctRegion] = d2("cn-desktop");
  const toastTimerRef = T2(null);
  const showToast = (tone, text) => {
    setToast({ tone, text });
    if (toastTimerRef.current !== null) {
      window.clearTimeout(toastTimerRef.current);
    }
    toastTimerRef.current = window.setTimeout(() => {
      setToast(null);
      toastTimerRef.current = null;
    }, 3600);
  };
  A2(() => {
    document.documentElement.setAttribute("data-theme", theme);
  }, [theme]);
  A2(() => {
    const onKeyDown = (e3) => {
      if (e3.key === "Escape") {
        setAddDeviceOpen(false);
        setDispatchPickerBatch(null);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
  A2(() => {
    let mounted = true;
    void window.fognasDesktop.osInfo().then((info) => {
      if (mounted) setPlatform(info.platform);
    });
    const loadInitial = async () => {
      try {
        const full = await window.fognasDesktop.getState();
        if (!mounted) return;
        setState(full);
        setTheme(full.config.theme || "vibe-matte");
        setControlUrl(full.config.controlUrl || "https://v.fogidc.com");
        setAcctControlUrl(full.config.controlUrl || "https://v.fogidc.com");
        setNodeId(full.config.nodeId || "");
        setAcctDeviceName(full.config.deviceName || "");
        setSendTargetDevice(full.config.defaultTargetNodeId || "fs-cn-synology-sa6400");
      } catch (err) {
        showToast("err", `\u8FDE\u63A5\u540E\u53F0\u670D\u52A1\u5931\u8D25: ${errorText(err)}`);
      }
    };
    void loadInitial();
    const unsub = window.fognasDesktop.onDaemonEvent((evt) => {
      if (!mounted) return;
      if (evt.type === "snapshot") {
        setState(evt.payload);
      } else if (evt.type === "status") {
        setState((prev) => prev ? { ...prev, health: evt.payload } : prev);
      } else if (evt.type === "transfer_progress") {
        const snap = evt.payload;
        setState((prev) => {
          if (!prev) return prev;
          const idx = prev.activeTransfers.findIndex((t3) => t3.planId === snap.planId);
          const next = [...prev.activeTransfers];
          if (idx >= 0) next[idx] = snap;
          else next.unshift(snap);
          const agg = next.reduce((acc, item) => acc + item.speedMbps, 0);
          return {
            ...prev,
            activeTransfers: next,
            health: {
              ...prev.health,
              activeCount: next.length,
              aggregateSpeedMbps: Number(agg.toFixed(2))
            }
          };
        });
      } else if (evt.type === "log") {
        const entry = evt.payload;
        setState((prev) => prev ? { ...prev, logs: [entry, ...prev.logs].slice(0, 120) } : prev);
      } else if (evt.type === "transfer_completed") {
        const rec = evt.payload;
        showToast("ok", `\u5DF2\u5B8C\u6210 ${rec.fileName} \xB7 ${rec.avgMbps.toFixed(1)} Mbps`);
      }
    });
    return () => {
      mounted = false;
      unsub();
    };
  }, []);
  const health = state?.health;
  const config = state?.config;
  const activeTransfers = state?.activeTransfers ?? [];
  const history = state?.history ?? [];
  const logs = state?.logs ?? [];
  const isMac = platform === "darwin";
  const defaultTargetId = config?.defaultTargetNodeId || "fs-cn-synology-sa6400";
  const meshDevices = w2(() => {
    const synced = state?.devices ?? [];
    if (synced.length > 0) {
      return synced.map((dev) => ({
        ...dev,
        isDefaultTarget: defaultTargetId ? dev.nodeId === defaultTargetId : dev.isDefaultTarget
      }));
    }
    return [];
  }, [state?.devices, defaultTargetId]);
  const defaultTargetDevice = w2(() => {
    const matched = meshDevices.find((d3) => d3.isDefaultTarget) ?? meshDevices[0];
    if (matched) return matched;
    return {
      nodeId: defaultTargetId,
      name: config?.defaultTargetLabel || "\u7FA4\u6656 NAS",
      kind: "nas",
      online: false,
      isCurrentDevice: false,
      isDefaultTarget: true,
      lastSeenAt: health?.configured ? "\u7B49\u5F85\u540C\u6B65" : "\u672A\u7ED1\u5B9A"
    };
  }, [meshDevices, defaultTargetId, config?.defaultTargetLabel, health?.configured]);
  const driveFiles = w2(() => {
    const map = /* @__PURE__ */ new Map();
    for (const file of state?.cloudFiles ?? []) {
      map.set(file.contentHash || file.fileName, file);
    }
    for (const rec of history) {
      if (rec.status !== "completed") continue;
      if (!map.has(rec.contentHash || rec.planId)) {
        map.set(rec.contentHash || rec.planId, {
          contentHash: rec.contentHash,
          fileName: rec.fileName,
          sizeBytes: rec.sizeBytes,
          updatedAt: rec.completedAt,
          storedOnLabel: defaultTargetDevice.name,
          category: inferCategory(rec.fileName),
          available: true
        });
      }
    }
    for (const act of activeTransfers) {
      if (!map.has(act.contentHash || act.planId)) {
        map.set(act.contentHash || act.planId, {
          contentHash: act.contentHash,
          fileName: act.fileName,
          sizeBytes: act.totalBytes,
          updatedAt: act.updatedAt,
          storedOnLabel: `${defaultTargetDevice.name} (\u540C\u6B65\u4E2D)`,
          category: inferCategory(act.fileName),
          available: true
        });
      }
    }
    return [...map.values()];
  }, [state?.cloudFiles, history, activeTransfers, defaultTargetDevice.name]);
  const homeRecentFiles = w2(() => {
    const cat = state?.driveCatalog;
    const trashed = cat?.trashedFiles ?? {};
    const purged = new Set(cat?.purgedKeys ?? []);
    const vaulted = new Set(cat?.vaultKeys ?? []);
    return driveFiles.filter((f4) => {
      const k2 = f4.contentHash || f4.fileName;
      return !trashed[k2] && !purged.has(k2) && !vaulted.has(k2);
    });
  }, [driveFiles, state?.driveCatalog]);
  const traffic = state?.traffic ?? null;
  const trafficBars = w2(() => {
    const daily = traffic?.daily ?? [];
    if (daily.length === 0) return [];
    const peak = Math.max(...daily.map((d3) => d3.gb), 0.1);
    return daily.map((d3) => ({
      day: d3.label,
      gb: d3.gb > 0 ? d3.gb.toFixed(2) : "0",
      pct: d3.gb > 0 ? Math.max(8, Math.round(d3.gb / peak * 100)) : 0,
      transfers: d3.transfers,
      avgMbps: d3.avgMbps
    }));
  }, [traffic]);
  const totalCarriedBytes = w2(() => {
    const doneBytes = history.reduce((acc, h3) => acc + (h3.status === "completed" ? h3.sizeBytes : 0), 0);
    const liveBytes = activeTransfers.reduce((acc, a4) => acc + a4.downloadedBytes, 0);
    return doneBytes + liveBytes;
  }, [history, activeTransfers]);
  const toggleSidebar = () => {
    setSidebarCollapsed((prev) => {
      const next = !prev;
      try {
        window.localStorage.setItem("fognas.sidebar.collapsed", next ? "1" : "0");
      } catch {
      }
      return next;
    });
  };
  const handleSetDefaultTarget = async (device) => {
    setSendTargetDevice(device.nodeId);
    try {
      const next = await window.fognasDesktop.updateSettings({
        defaultTargetNodeId: device.nodeId,
        defaultTargetLabel: device.name
      });
      setState(next);
      showToast("ok", `\u9ED8\u8BA4\u5B58\u5165\u76EE\u6807\u5DF2\u8BBE\u4E3A\uFF1A${device.name}`);
    } catch (err) {
      showToast("err", errorText(err));
    }
  };
  const handleDispatchFile = async (file, targetNodeId, targetLabel) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "\u8BF7\u5148\u7ED1\u5B9A\u8BBE\u5907\u63A5\u5165\u63A7\u5236\u9762");
      return;
    }
    const targetId = targetNodeId || health.nodeId;
    setDispatchingHash(file.contentHash);
    try {
      const res = await window.fognasDesktop.dispatchTransfer({
        contentHash: file.contentHash,
        targetNodeId: targetId
      });
      setDispatchPickerBatch(null);
      const destName = targetLabel || meshDevices.find((d3) => d3.nodeId === res.targetNodeId)?.name || res.targetNodeId;
      showToast("ok", `\u5DF2\u521B\u5EFA\u4F20\u8F93\u4EFB\u52A1\uFF1A${res.fileName} \u2192 ${destName} (${res.requestId})`);
      if (res.targetNodeId === health.nodeId) {
        setTab("transfers");
      }
    } catch (err) {
      showToast("err", `\u4E0B\u53D1\u4F20\u8F93\u5931\u8D25\uFF1A${errorText(err)}`);
    } finally {
      setDispatchingHash("");
    }
  };
  const handleDispatchBatch = async (files, targetNodeId, targetLabel) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "\u8BF7\u5148\u7ED1\u5B9A\u8BBE\u5907\u63A5\u5165\u63A7\u5236\u9762");
      return;
    }
    const available = files.filter((f4) => f4.available !== false && f4.contentHash);
    if (available.length === 0) {
      showToast("err", "\u5F53\u524D\u6240\u9009\u9879\u76EE\u4E2D\u6CA1\u6709\u53EF\u4E0B\u53D1\u7684\u53EF\u7528\u6587\u4EF6");
      return;
    }
    const capped = available.slice(0, 20);
    setDispatchPickerBatch(null);
    let okCount = 0;
    let firstErr = "";
    for (const file of capped) {
      setDispatchingHash(file.contentHash);
      try {
        await window.fognasDesktop.dispatchTransfer({
          contentHash: file.contentHash,
          targetNodeId
        });
        okCount += 1;
      } catch (err) {
        if (!firstErr) firstErr = errorText(err);
      }
    }
    setDispatchingHash("");
    if (okCount > 0) {
      const extra = available.length > 20 ? `\uFF08\u5355\u6279\u4E0A\u9650 20 \u4E2A\uFF0C\u5171 ${available.length} \u4E2A\uFF09` : "";
      showToast("ok", `\u5DF2\u6279\u91CF\u521B\u5EFA ${okCount} \u4E2A\u4F20\u8F93\u4EFB\u52A1 \u2192 ${targetLabel}${extra}`);
      if (targetNodeId === health.nodeId) {
        setTab("transfers");
      }
    } else if (firstErr) {
      showToast("err", `\u6279\u91CF\u4E0B\u53D1\u5931\u8D25\uFF1A${firstErr}`);
    }
  };
  const handleSyncWorkspace = async () => {
    try {
      const next = await window.fognasDesktop.syncWorkspace();
      setState(next);
      showToast("info", `\u5DF2\u540C\u6B65\u4E91\u7AEF\u6570\u636E\uFF1A${next.devices.length} \u53F0\u8BBE\u5907 \xB7 ${next.cloudFiles.length} \u4E2A\u6587\u4EF6`);
    } catch (err) {
      showToast("err", `\u540C\u6B65\u5931\u8D25\uFF1A${errorText(err)}`);
    }
  };
  const handleUpdateDriveCatalog = async (patch) => {
    try {
      const next = await window.fognasDesktop.updateDriveCatalog(patch);
      setState(next);
    } catch (err) {
      showToast("err", `\u4FDD\u5B58\u76EE\u5F55\u7ED3\u6784\u5931\u8D25\uFF1A${errorText(err)}`);
    }
  };
  const handleAutoOrganizeDrive = async () => {
    try {
      const res = await window.fognasDesktop.autoOrganizeDrive(true);
      setState(res.state);
      if (res.movedCount > 0) {
        showToast("ok", `\u5DF2\u81EA\u52A8\u6574\u7406 ${res.movedCount} \u4E2A\u6587\u4EF6\u5230 ${res.folderCount} \u4E2A\u6587\u4EF6\u5939`);
      } else {
        showToast("info", `\u6240\u6709\u6587\u4EF6\u5747\u5DF2\u89C4\u6574\u5728 ${res.folderCount} \u4E2A\u6587\u4EF6\u5939\u4E2D`);
      }
    } catch (err) {
      showToast("err", `\u81EA\u52A8\u6574\u7406\u5931\u8D25\uFF1A${errorText(err)}`);
    }
  };
  const handleSetupVaultPasscode = async (passcode, currentPasscode) => {
    try {
      const next = await window.fognasDesktop.setupVaultPasscode({ passcode, currentPasscode });
      setState(next);
      showToast("ok", currentPasscode ? "\u9690\u85CF\u7A7A\u95F4\u53E3\u4EE4\u5DF2\u66F4\u65B0" : "\u9690\u85CF\u7A7A\u95F4\u5DF2\u5F00\u542F\u5E76\u89E3\u9501");
      return true;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };
  const handleVerifyVaultPasscode = async (passcode) => {
    try {
      const res = await window.fognasDesktop.verifyVaultPasscode(passcode);
      if (res.ok) {
        showToast("ok", "\u9690\u85CF\u7A7A\u95F4\u5DF2\u89E3\u9501");
        return true;
      }
      return false;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };
  const handleAddBackupRule = async (payload) => {
    try {
      const next = await window.fognasDesktop.addBackupRule(payload);
      setState(next);
      showToast(
        "ok",
        payload.enabled ? "\u5DF2\u6DFB\u52A0\u5907\u4EFD\u89C4\u5219\u5E76\u5F00\u542F\u5B9A\u65F6\u81EA\u52A8\u76D1\u542C" : "\u5DF2\u6DFB\u52A0\u5907\u4EFD\u89C4\u5219\uFF08\u5F53\u524D\u5DF2\u6682\u505C\u81EA\u52A8\u76D1\u542C\uFF0C\u4EC5\u624B\u52A8\u6A21\u5F0F\uFF09"
      );
      return true;
    } catch (err) {
      showToast("err", errorText(err));
      return false;
    }
  };
  const handleUpdateBackupRule = async (id, patch) => {
    try {
      const next = await window.fognasDesktop.updateBackupRule(id, patch);
      setState(next);
      if (patch.enabled !== void 0) {
        showToast("info", patch.enabled ? "\u5DF2\u5F00\u542F\u8BE5\u76EE\u5F55\u5B9A\u65F6\u81EA\u52A8\u5907\u4EFD" : "\u5DF2\u6682\u505C\u8BE5\u76EE\u5F55\u81EA\u52A8\u76D1\u542C\uFF08\u5207\u6362\u4E3A\u624B\u52A8\u6A21\u5F0F\uFF09");
      }
    } catch (err) {
      showToast("err", errorText(err));
    }
  };
  const handleDeleteBackupRule = async (id) => {
    try {
      const next = await window.fognasDesktop.deleteBackupRule(id);
      setState(next);
      showToast("info", "\u5DF2\u79FB\u9664\u81EA\u52A8\u5907\u4EFD\u89C4\u5219\uFF08\u4E0D\u5F71\u54CD\u672C\u5730\u4E0E NAS \u6587\u4EF6\uFF09");
    } catch (err) {
      showToast("err", errorText(err));
    }
  };
  const handleScanBackupRule = async (id, dryRun) => {
    try {
      const res = await window.fognasDesktop.scanBackupRule(id, dryRun);
      setState(res.state);
      if (dryRun) {
        showToast("info", `\u9884\u68C0\u5B8C\u6210\uFF1A\u53D1\u73B0 ${res.pendingCount} \u4E2A\u5F85\u5907\u4EFD\u6587\u4EF6\uFF08\u672A\u89E6\u53D1\u4E0A\u4F20\uFF09`);
      } else if (res.queuedCount > 0) {
        showToast("ok", `\u5DF2\u624B\u52A8\u89E6\u53D1\u5907\u4EFD ${res.queuedCount} \u4E2A\u65B0\u589E/\u53D8\u66F4\u6587\u4EF6`);
      } else {
        showToast("info", `\u76EE\u5F55\u5DF2\u662F\u6700\u65B0\u72B6\u6001\uFF08\u672A\u53D8\u66F4 ${res.unchangedCount} \u4E2A\u6587\u4EF6\uFF09`);
      }
      return res;
    } catch (err) {
      showToast("err", errorText(err));
      return null;
    }
  };
  const handleProbeCloudAdd = async (urls) => {
    try {
      const res = await window.fognasDesktop.probeCloudAdd(urls);
      return res.items;
    } catch (err) {
      showToast("err", `\u94FE\u63A5\u9884\u68C0\u5931\u8D25\uFF1A${errorText(err)}`);
      return null;
    }
  };
  const handleStartCloudAdd = async (payload) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "\u8BF7\u5148\u7ED1\u5B9A\u8BBE\u5907\u63A5\u5165\u63A7\u5236\u9762");
      return null;
    }
    try {
      const res = await window.fognasDesktop.startCloudAdd(payload);
      showToast("ok", `\u5DF2\u63D0\u4EA4 ${res.queued} \u4E2A\u4E91\u6DFB\u52A0\u4EFB\u52A1\uFF0C\u62C9\u53D6\u540E\u81EA\u52A8\u5B58\u5165\u300C${res.targetLabel}\u300D`);
      return res;
    } catch (err) {
      showToast("err", `\u63D0\u4EA4\u4E91\u6DFB\u52A0\u5931\u8D25\uFF1A${errorText(err)}`);
      return null;
    }
  };
  const startUploadPaths = async (filePaths, targetNodeId, targetName, targetFolderId, targetFolder) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "\u8BF7\u5148\u7ED1\u5B9A\u8BBE\u5907\u63A5\u5165\u63A7\u5236\u9762");
      return;
    }
    const cleanPaths = filePaths.map((p3) => p3.trim()).filter(Boolean);
    if (cleanPaths.length === 0) return;
    const resolvedTargetId = targetNodeId || defaultTargetDevice.nodeId;
    try {
      const res = await window.fognasDesktop.uploadFiles({
        filePaths: cleanPaths,
        targetNodeId: resolvedTargetId,
        targetFolderId: targetFolderId ?? null,
        targetFolder: targetFolder && targetFolder.trim() ? targetFolder.trim() : null
      });
      const destLabel = targetName || res.targetLabel || defaultTargetDevice.name;
      const folderSuffix = targetFolder && targetFolder.trim() ? ` / ${targetFolder.trim()}` : "";
      showToast(
        "ok",
        `\u5DF2\u5F00\u59CB\u591A\u8DEF\u4E0A\u4F20 ${res.queued} \u4E2A\u6587\u4EF6 \u2192 ${destLabel}${folderSuffix}${res.skipped > 0 ? `\uFF08\u8DF3\u8FC7 ${res.skipped} \u9879\uFF09` : ""}`
      );
      setTab("transfers");
    } catch (err) {
      showToast("err", `\u542F\u52A8\u4E0A\u4F20\u5931\u8D25\uFF1A${errorText(err)}`);
    }
  };
  const dropCtxRef = T2({
    tab,
    currentNasPath,
    currentDriveFolder,
    sendTargetDevice,
    meshDevices,
    defaultTargetDevice,
    startUploadPaths
  });
  dropCtxRef.current = {
    tab,
    currentNasPath,
    currentDriveFolder,
    sendTargetDevice,
    meshDevices,
    defaultTargetDevice,
    startUploadPaths
  };
  A2(() => {
    const sub = window.fognasDesktop.onNativeFileDrop;
    if (typeof sub !== "function") return;
    const unsub = sub((evt) => {
      if (evt.kind === "enter") {
        setNativeDragState({ count: evt.count ?? (Array.isArray(evt.paths) ? evt.paths.length : 0) });
        return;
      }
      if (evt.kind === "over") {
        setNativeDragState((prev) => prev ?? { count: 0 });
        return;
      }
      if (evt.kind === "leave") {
        setNativeDragState(null);
        return;
      }
      if (evt.kind === "drop") {
        setNativeDragState(null);
        const paths = Array.isArray(evt.paths) ? evt.paths.map((p3) => String(p3).trim()).filter(Boolean) : [];
        if (paths.length === 0) return;
        const ctx = dropCtxRef.current;
        if (ctx.tab === "nas") {
          void ctx.startUploadPaths(
            paths,
            ctx.defaultTargetDevice.nodeId,
            ctx.defaultTargetDevice.name,
            null,
            ctx.currentNasPath || null
          );
          return;
        }
        if (ctx.tab === "drive") {
          const targetObj = ctx.meshDevices.find((d3) => d3.nodeId === ctx.sendTargetDevice) ?? ctx.defaultTargetDevice;
          void ctx.startUploadPaths(paths, targetObj.nodeId, targetObj.name, ctx.currentDriveFolder.id, null);
          return;
        }
        void ctx.startUploadPaths(paths, ctx.defaultTargetDevice.nodeId, ctx.defaultTargetDevice.name, null, null);
      }
    });
    return () => unsub();
  }, []);
  const handleQuickUploadToNas = async (targetNodeId, targetName, mode = "files", targetFolderId) => {
    if (!health?.configured) {
      setAddDeviceOpen(true);
      showToast("info", "\u8BF7\u5148\u7ED1\u5B9A\u8BBE\u5907\u63A5\u5165\u63A7\u5236\u9762");
      return;
    }
    if (window.fognasDesktop.isBrowserPreview) {
      showToast("info", "\u5F53\u524D\u662F\u6D4F\u89C8\u5668\u9884\u89C8\u6A21\u5F0F\uFF1B\u9009\u62E9\u672C\u5730\u6587\u4EF6\u4E0A\u4F20\u8BF7\u5728 FogNAS \u684C\u9762\u5BA2\u6237\u7AEF\u7A97\u53E3\u64CD\u4F5C");
      return;
    }
    const destLabel = targetName || defaultTargetDevice.name;
    if (mode === "folder") {
      const pickedDir = await window.fognasDesktop.pickDirectory(`\u9009\u62E9\u8981\u5B58\u5165 ${destLabel} \u7684\u6587\u4EF6\u5939`);
      if (!pickedDir) return;
      await startUploadPaths([pickedDir], targetNodeId, destLabel, targetFolderId);
      return;
    }
    const pickedFiles = await window.fognasDesktop.pickFiles(`\u9009\u62E9\u8981\u4E0A\u4F20\u5B58\u5165 ${destLabel} \u7684\u6587\u4EF6`);
    if (!pickedFiles || pickedFiles.length === 0) return;
    await startUploadPaths(pickedFiles, targetNodeId, destLabel, targetFolderId);
  };
  const handleUploadToNasPath = async (mode) => {
    const dest = currentNasPath ? `${defaultTargetDevice.name} / ${currentNasPath}` : defaultTargetDevice.name;
    let picked = [];
    if (mode === "folder") {
      const dir = await window.fognasDesktop.pickDirectory(`\u9009\u62E9\u8981\u4E0A\u4F20\u5230 ${dest} \u7684\u6587\u4EF6\u5939`);
      if (dir) picked = [dir];
    } else {
      picked = await window.fognasDesktop.pickFiles(`\u9009\u62E9\u8981\u4E0A\u4F20\u5230 ${dest} \u7684\u6587\u4EF6`) ?? [];
    }
    if (picked.length === 0) return;
    await startUploadPaths(picked, defaultTargetDevice.nodeId, defaultTargetDevice.name, null, currentNasPath || null);
  };
  const parseBundleText = (raw) => {
    setBundleJson(raw);
    try {
      const parsed = JSON.parse(raw);
      if (typeof parsed.control_url === "string") setControlUrl(parsed.control_url);
      if (typeof parsed.controlUrl === "string") setControlUrl(parsed.controlUrl);
      if (typeof parsed.node_id === "string") setNodeId(parsed.node_id);
      if (typeof parsed.nodeId === "string") setNodeId(parsed.nodeId);
      if (typeof parsed.node_token === "string") setNodeToken(parsed.node_token);
      if (typeof parsed.nodeToken === "string") setNodeToken(parsed.nodeToken);
      if (typeof parsed.provider_ca_pem === "string") setProviderCaPem(parsed.provider_ca_pem);
      if (typeof parsed.providerCaPem === "string") setProviderCaPem(parsed.providerCaPem);
      showToast("info", "\u5DF2\u81EA\u52A8\u89E3\u6790\u51ED\u8BC1\u914D\u7F6E");
    } catch {
    }
  };
  const handleImportBundleFile = async () => {
    const file = await window.fognasDesktop.pickTextFile("\u5BFC\u5165\u8BBE\u5907\u51ED\u8BC1 (JSON) \u6216\u8BC1\u4E66 (PEM)");
    if (!file) return;
    if (file.content.includes("-----BEGIN CERTIFICATE-----")) {
      setProviderCaPem(file.content);
      showToast("info", `\u5DF2\u8F7D\u5165\u5B89\u5168\u8BC1\u4E66: ${file.filePath}`);
    } else {
      parseBundleText(file.content);
    }
  };
  const handleBindBundle = async () => {
    setBusy(true);
    try {
      const res = await window.fognasDesktop.onboardBundle({
        controlUrl,
        nodeId,
        nodeToken,
        providerCaPem: providerCaPem.trim() || void 0
      });
      setState(res.state);
      setNodeToken("");
      setAddDeviceOpen(false);
      showToast("ok", "\u8BBE\u5907\u5DF2\u6210\u529F\u63A5\u5165\u4E92\u8054\u7F51\u7EDC");
    } catch (err) {
      showToast("err", errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const handleAccountRegister = async () => {
    setBusy(true);
    try {
      const res = await window.fognasDesktop.onboardAccount({
        controlUrl: acctControlUrl,
        username: acctUser,
        password: acctPass,
        deviceName: acctDeviceName,
        region: acctRegion,
        providerCaPem: providerCaPem.trim() || void 0
      });
      setState(res.state);
      setAcctPass("");
      setAddDeviceOpen(false);
      showToast("ok", `\u8BBE\u5907 ${acctDeviceName || "\u672C\u673A"} \u5DF2\u5B8C\u6210\u4E00\u952E\u6CE8\u518C\u5E76\u63A5\u5165\u4E92\u8054`);
    } catch (err) {
      showToast("err", errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const handlePickOutputDir = async () => {
    const picked = await window.fognasDesktop.pickDirectory("\u9009\u62E9\u672C\u673A\u4E0B\u8F7D\u4FDD\u5B58\u76EE\u5F55");
    if (!picked) return;
    const next = await window.fognasDesktop.updateSettings({ outputDir: picked });
    setState(next);
    showToast("ok", `\u672C\u673A\u4E0B\u8F7D\u76EE\u5F55\u5DF2\u66F4\u65B0\u4E3A ${picked}`);
  };
  const handleThemeChange = async (nextTheme) => {
    setTheme(nextTheme);
    try {
      const next = await window.fognasDesktop.updateSettings({ theme: nextTheme });
      setState(next);
    } catch {
    }
  };
  const statusPill = w2(() => {
    if (!health) return { tone: "idle", label: "\u670D\u52A1\u542F\u52A8\u4E2D\u2026" };
    if (!health.configured) return { tone: "warn", label: "\u5F85\u767B\u5F55\u7ED1\u5B9A" };
    if (health.activeCount > 0) return { tone: "working", label: `\u9AD8\u901F\u4F20\u8F93 \xB7 ${health.aggregateSpeedMbps.toFixed(1)} Mbps` };
    if (health.paused) return { tone: "idle", label: "\u4F20\u8F93\u5DF2\u6682\u505C" };
    return { tone: "ok", label: `${meshDevices.filter((d3) => d3.online).length} \u53F0\u8BBE\u5907\u5DF2\u4E92\u8054` };
  }, [health, meshDevices]);
  return /* @__PURE__ */ a3("div", { class: "app-shell", children: [
    /* @__PURE__ */ a3("aside", { class: `sidebar ${sidebarCollapsed ? "is-collapsed" : "is-expanded"}`, children: [
      /* @__PURE__ */ a3("div", { class: "sidebar-head", children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "sidebar-brand-btn",
            title: "\u8FD4\u56DE\u9996\u9875",
            onClick: () => setTab("home"),
            children: [
              /* @__PURE__ */ a3("span", { class: "brand-mark", children: "FN" }),
              !sidebarCollapsed && /* @__PURE__ */ a3("div", { class: "brand-text", children: [
                /* @__PURE__ */ a3("span", { class: "brand-name", children: "FogNAS" }),
                /* @__PURE__ */ a3("span", { class: "brand-tag", children: "\u79C1\u6709\u52A0\u901F\u4E91\u76D8" })
              ] })
            ]
          }
        ),
        !sidebarCollapsed && /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "sidebar-toggle-btn",
            title: "\u6536\u8D77\u5DE6\u4FA7\u680F",
            "aria-label": "\u6536\u8D77\u5DE6\u4FA7\u680F",
            onClick: toggleSidebar,
            children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "16", height: "16", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
              /* @__PURE__ */ a3("rect", { x: "3", y: "4", width: "18", height: "16", rx: "2" }),
              /* @__PURE__ */ a3("path", { d: "M9 4v16M15 9l-3 3 3 3", "stroke-linecap": "round", "stroke-linejoin": "round" })
            ] })
          }
        )
      ] }),
      sidebarCollapsed && /* @__PURE__ */ a3(
        "button",
        {
          type: "button",
          class: "rail-btn",
          title: "\u5C55\u5F00\u5DE6\u4FA7\u680F",
          "aria-label": "\u5C55\u5F00\u5DE6\u4FA7\u680F",
          onClick: toggleSidebar,
          children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
            /* @__PURE__ */ a3("rect", { x: "3", y: "4", width: "18", height: "16", rx: "2" }),
            /* @__PURE__ */ a3("path", { d: "M9 4v16M13 9l3 3-3 3", "stroke-linecap": "round", "stroke-linejoin": "round" })
          ] })
        }
      ),
      /* @__PURE__ */ a3("nav", { class: "sidebar-nav", children: [
        !sidebarCollapsed && /* @__PURE__ */ a3("div", { class: "sidebar-group-label", children: "\u4E91\u76D8\u4E0E\u4F20\u8F93" }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "home" ? "is-active" : ""}`,
            title: "\u9996\u9875",
            onClick: () => setTab("home"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M3 10.5L12 3l9 7.5V20a1 1 0 01-1 1h-5.5v-6.5h-5V21H4a1 1 0 01-1-1v-9.5z", "stroke-linejoin": "round" }) }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u9996\u9875" })
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "drive" ? "is-active" : ""}`,
            title: "\u6211\u7684\u4E91\u76D8",
            onClick: () => setTab("drive"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z", "stroke-linejoin": "round" }) }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u6211\u7684\u4E91\u76D8" })
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "nas" ? "is-active" : ""}`,
            title: "NAS \u5B58\u50A8",
            onClick: () => setTab("nas"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
                /* @__PURE__ */ a3("rect", { x: "3", y: "4", width: "18", height: "7", rx: "1.5" }),
                /* @__PURE__ */ a3("rect", { x: "3", y: "13", width: "18", height: "7", rx: "1.5" }),
                /* @__PURE__ */ a3("path", { d: "M7 7.5h.01M7 16.5h.01", "stroke-linecap": "round", "stroke-width": "2.4" })
              ] }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "NAS \u5B58\u50A8" })
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "transfers" ? "is-active" : ""}`,
            title: "\u4F20\u8F93\u961F\u5217",
            onClick: () => setTab("transfers"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: /* @__PURE__ */ a3("path", { d: "M7 16V4m0 0L3 8m4-4l4 4M17 8v12m0 0l4-4m-4 4l-4-4", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u4F20\u8F93\u961F\u5217" }),
              activeTransfers.length > 0 && /* @__PURE__ */ a3("span", { class: sidebarCollapsed ? "rail-badge" : "nav-pill-badge", children: activeTransfers.length })
            ]
          }
        ),
        !sidebarCollapsed && /* @__PURE__ */ a3("div", { class: "sidebar-group-label", style: { marginTop: "10px" }, children: "\u4E92\u8054\u4E0E\u6982\u89C8" }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "dashboard" ? "is-active" : ""}`,
            title: "\u4EEA\u8868\u76D8",
            onClick: () => setTab("dashboard"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
                /* @__PURE__ */ a3("rect", { x: "3", y: "3", width: "7", height: "9", rx: "1.5" }),
                /* @__PURE__ */ a3("rect", { x: "14", y: "3", width: "7", height: "5", rx: "1.5" }),
                /* @__PURE__ */ a3("rect", { x: "14", y: "12", width: "7", height: "9", rx: "1.5" }),
                /* @__PURE__ */ a3("rect", { x: "3", y: "16", width: "7", height: "5", rx: "1.5" })
              ] }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u4EEA\u8868\u76D8" })
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "devices" ? "is-active" : ""}`,
            title: "\u4E92\u8054\u8BBE\u5907",
            onClick: () => setTab("devices"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
                /* @__PURE__ */ a3("rect", { x: "2", y: "4", width: "13", height: "10", rx: "2" }),
                /* @__PURE__ */ a3("path", { d: "M8 14v4m-3 0h6", "stroke-linecap": "round" }),
                /* @__PURE__ */ a3("rect", { x: "15", y: "9", width: "7", height: "11", rx: "1.5" })
              ] }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u4E92\u8054\u8BBE\u5907" }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-meta-count", children: meshDevices.length })
            ]
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `nav-item ${tab === "settings" ? "is-active" : ""}`,
            title: "\u504F\u597D\u8BBE\u7F6E",
            onClick: () => setTab("settings"),
            children: [
              /* @__PURE__ */ a3("span", { class: "nav-icon", children: /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "18", height: "18", fill: "none", stroke: "currentColor", "stroke-width": "1.8", children: [
                /* @__PURE__ */ a3("path", { d: "M12 15a3 3 0 100-6 3 3 0 000 6z" }),
                /* @__PURE__ */ a3("path", { d: "M19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z" })
              ] }) }),
              !sidebarCollapsed && /* @__PURE__ */ a3("span", { class: "nav-label", children: "\u8BBE\u7F6E" })
            ]
          }
        )
      ] }),
      /* @__PURE__ */ a3("div", { class: "sidebar-foot", children: !sidebarCollapsed ? /* @__PURE__ */ a3("div", { class: "sidebar-node-card", children: [
        /* @__PURE__ */ a3("div", { class: "node-card-top", children: [
          /* @__PURE__ */ a3("span", { class: "status-dot dot-ok" }),
          /* @__PURE__ */ a3("span", { class: "node-card-id", children: [
            "\u9ED8\u8BA4\u5B58\u5165 \xB7 ",
            defaultTargetDevice.name
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "nas-mini-bar", children: /* @__PURE__ */ a3(
          "div",
          {
            class: "nas-mini-fill",
            style: {
              width: `${storageUsedPct4(defaultTargetDevice.storageFreeGb, defaultTargetDevice.storageTotalGb)}%`
            }
          }
        ) }),
        /* @__PURE__ */ a3("div", { class: "node-card-meta", children: [
          defaultTargetDevice.storageTotalGb ? `\u53EF\u7528 ${formatStorageGb5(defaultTargetDevice.storageFreeGb)} / ${formatStorageGb5(defaultTargetDevice.storageTotalGb)}` : defaultTargetDevice.lastSeenAt,
          " ",
          "\xB7 \u591A\u901A\u9053\u81EA\u52A8\u52A0\u901F"
        ] })
      ] }) : /* @__PURE__ */ a3("div", { class: "rail-status-dot", title: `\u9ED8\u8BA4\u5B58\u5165\uFF1A${defaultTargetDevice.name}`, children: /* @__PURE__ */ a3("span", { class: `status-dot dot-${statusPill.tone}` }) }) })
    ] }),
    /* @__PURE__ */ a3("div", { class: "app-body", children: [
      /* @__PURE__ */ a3("header", { class: `top-bar ${isMac ? "is-mac" : ""}`, children: [
        /* @__PURE__ */ a3("div", { class: "top-left", children: [
          /* @__PURE__ */ a3("span", { class: "top-title", children: tab === "home" ? "\u9996\u9875" : tab === "drive" ? "\u6211\u7684\u4E91\u76D8" : tab === "nas" ? "NAS \u5B58\u50A8" : tab === "transfers" ? "\u4F20\u8F93\u961F\u5217" : tab === "dashboard" ? "\u6D41\u91CF\u4E0E\u8FD0\u884C\u4EEA\u8868\u76D8" : tab === "devices" ? "\u4E92\u8054\u8BBE\u5907" : "\u504F\u597D\u8BBE\u7F6E" }),
          /* @__PURE__ */ a3("span", { class: `status-pill tone-${statusPill.tone}`, children: [
            /* @__PURE__ */ a3("span", { class: "status-dot" }),
            statusPill.label
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "top-actions", children: [
          /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "top-theme-btn",
              title: theme === "paper" ? "\u5207\u6362\u6DF1\u8272\u54D1\u5149\u5916\u89C2" : "\u5207\u6362\u6E05\u723D\u6D45\u8272\u5916\u89C2",
              "aria-label": "\u5207\u6362\u660E\u6697\u4E3B\u9898",
              onClick: () => void handleThemeChange(theme === "paper" ? "vibe-matte" : "paper"),
              children: [
                theme === "paper" ? /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: /* @__PURE__ */ a3("path", { d: "M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z", "stroke-linecap": "round", "stroke-linejoin": "round" }) }) : /* @__PURE__ */ a3("svg", { viewBox: "0 0 24 24", width: "14", height: "14", fill: "none", stroke: "currentColor", "stroke-width": "1.9", children: [
                  /* @__PURE__ */ a3("circle", { cx: "12", cy: "12", r: "4" }),
                  /* @__PURE__ */ a3("path", { d: "M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41", "stroke-linecap": "round" })
                ] }),
                /* @__PURE__ */ a3("span", { children: theme === "paper" ? "\u6DF1\u8272" : "\u6D45\u8272" })
              ]
            }
          ),
          tab !== "drive" && tab !== "home" && tab !== "transfers" && /* @__PURE__ */ a3(
            "button",
            {
              type: "button",
              class: "btn-primary-sm",
              onClick: () => void handleQuickUploadToNas(),
              children: "+ \u4E0A\u4F20\u5B58\u5165 NAS"
            }
          ),
          !isMac && /* @__PURE__ */ a3("div", { class: "win-controls", children: [
            /* @__PURE__ */ a3("button", { type: "button", class: "win-btn", onClick: () => void window.fognasDesktop.windowControl("minimize"), children: "\u2500" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "win-btn", onClick: () => void window.fognasDesktop.windowControl("maximize"), children: "\u25A1" }),
            /* @__PURE__ */ a3("button", { type: "button", class: "win-btn is-close", title: "\u9690\u85CF\u5230\u6258\u76D8\uFF08\u540E\u53F0\u7EE7\u7EED\u4F20\u8F93\uFF09", onClick: () => void window.fognasDesktop.windowControl("close"), children: "\u2715" })
          ] })
        ] })
      ] }),
      toast && /* @__PURE__ */ a3("div", { class: `toast-float tone-${toast.tone}`, role: "status", "aria-live": "polite", children: [
        /* @__PURE__ */ a3("span", { class: "toast-float-dot", "aria-hidden": "true" }),
        /* @__PURE__ */ a3("span", { class: "toast-float-text", children: toast.text }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "toast-float-close",
            "aria-label": "\u5173\u95ED\u63D0\u793A",
            onClick: () => {
              if (toastTimerRef.current !== null) {
                window.clearTimeout(toastTimerRef.current);
                toastTimerRef.current = null;
              }
              setToast(null);
            },
            children: "\u2715"
          }
        )
      ] }),
      /* @__PURE__ */ a3("main", { class: `main-canvas ${tab === "drive" ? "is-drive-canvas" : ""}`, children: [
        tab === "home" && /* @__PURE__ */ a3(
          HomeView,
          {
            health,
            defaultTargetDevice,
            meshDevices,
            activeTransfers,
            homeRecentFiles,
            driveCatalog: state?.driveCatalog,
            backupRules: state?.backupRules ?? [],
            traffic,
            totalCarriedBytes,
            dispatchingHash,
            isMac,
            onQuickUpload: (targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName),
            onDispatchFile: (file, targetNodeId, targetLabel) => void handleDispatchFile(file, targetNodeId, targetLabel),
            onNavigateTab: setTab,
            onOpenAddDevice: () => setAddDeviceOpen(true)
          }
        ),
        tab === "drive" && /* @__PURE__ */ a3(
          DriveView,
          {
            driveFiles,
            driveCatalog: state?.driveCatalog,
            backupRules: state?.backupRules ?? [],
            meshDevices,
            defaultTargetDevice,
            activeTransfers,
            history,
            health,
            isMac,
            sendTargetDevice,
            dispatchingHash,
            onChangeSendTarget: setSendTargetDevice,
            onQuickUpload: (targetNodeId, targetName, mode, targetFolderId) => void handleQuickUploadToNas(targetNodeId, targetName, mode, targetFolderId),
            onDropFiles: (paths, targetNodeId, targetName, targetFolderId) => void startUploadPaths(paths, targetNodeId, targetName, targetFolderId),
            onFolderChange: (folderId, folderName) => setCurrentDriveFolder(
              (prev) => prev.id === folderId && prev.name === folderName ? prev : { id: folderId, name: folderName }
            ),
            onDispatchFile: (file, targetNodeId, targetLabel) => void handleDispatchFile(file, targetNodeId, targetLabel),
            onDispatchBatch: (files, targetNodeId, targetLabel) => void handleDispatchBatch(files, targetNodeId, targetLabel),
            onOpenDispatchPicker: (file) => setDispatchPickerBatch({ label: file.fileName, files: [file] }),
            onOpenBatchDispatchPicker: (label, files) => setDispatchPickerBatch({ label, files }),
            onSyncWorkspace: handleSyncWorkspace,
            onUpdateDriveCatalog: handleUpdateDriveCatalog,
            onAutoOrganizeDrive: handleAutoOrganizeDrive,
            onSetupVaultPasscode: handleSetupVaultPasscode,
            onVerifyVaultPasscode: handleVerifyVaultPasscode,
            onAddBackupRule: handleAddBackupRule,
            onUpdateBackupRule: handleUpdateBackupRule,
            onDeleteBackupRule: handleDeleteBackupRule,
            onScanBackupRule: handleScanBackupRule,
            onProbeCloudAdd: handleProbeCloudAdd,
            onStartCloudAdd: handleStartCloudAdd,
            onCancelTransfer: (planId) => void window.fognasDesktop.cancelTransfer(planId),
            onNavigateTab: setTab,
            onToast: showToast
          }
        ),
        tab === "transfers" && /* @__PURE__ */ a3(
          TransfersView,
          {
            health,
            outputDir: config?.outputDir,
            defaultTargetDevice,
            visibleDriveFiles: homeRecentFiles,
            activeTransfers,
            history,
            isMac,
            onPollNow: () => void window.fognasDesktop.pollNow().then((r3) => showToast("info", `\u5DF2\u540C\u6B65\u961F\u5217\uFF1A\u6D3B\u8DC3 ${r3.active} \u4E2A\u4EFB\u52A1`)),
            onTogglePause: () => void window.fognasDesktop.setPaused(!health?.paused),
            onCancelTransfer: (planId) => void window.fognasDesktop.cancelTransfer(planId),
            onQuickUpload: () => void handleQuickUploadToNas(),
            onNavigateDrive: () => setTab("drive"),
            onToast: showToast
          }
        ),
        tab === "dashboard" && /* @__PURE__ */ a3(
          DashboardView,
          {
            health,
            traffic,
            totalCarriedBytes,
            trafficBars,
            meshDevices,
            defaultTargetDevice,
            visibleDriveFiles: homeRecentFiles,
            onSyncWorkspace: handleSyncWorkspace,
            onQuickUpload: (targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName),
            onNavigateTab: setTab
          }
        ),
        tab === "nas" && /* @__PURE__ */ a3(NasView, { onPathChange: setCurrentNasPath, onUpload: (mode) => void handleUploadToNasPath(mode) }),
        tab === "devices" && /* @__PURE__ */ a3(
          DevicesView,
          {
            health,
            meshDevices,
            defaultTargetDevice,
            visibleDriveFiles: homeRecentFiles,
            onSyncWorkspace: handleSyncWorkspace,
            onOpenAddDevice: () => setAddDeviceOpen(true),
            onQuickUpload: (targetNodeId, targetName) => void handleQuickUploadToNas(targetNodeId, targetName),
            onSetDefaultTarget: (dev) => void handleSetDefaultTarget(dev),
            onNavigateDrive: () => setTab("drive"),
            onToast: showToast
          }
        ),
        tab === "settings" && /* @__PURE__ */ a3(
          SettingsView,
          {
            health,
            config,
            meshDevices,
            defaultTargetDevice,
            theme,
            logs,
            isMac,
            onSetDefaultTarget: (dev) => void handleSetDefaultTarget(dev),
            onPickOutputDir: () => void handlePickOutputDir(),
            onThemeChange: (nextTheme) => void handleThemeChange(nextTheme),
            onUpdateSettings: async (patch) => {
              const next = await window.fognasDesktop.updateSettings(patch);
              setState(next);
            },
            onOpenAddDevice: () => setAddDeviceOpen(true),
            onRestartDaemon: () => void window.fognasDesktop.restartDaemon().then(() => showToast("info", "\u540E\u53F0\u670D\u52A1\u5DF2\u91CD\u542F")),
            onShutdownAndQuit: () => void window.fognasDesktop.shutdownAndQuit(),
            onToast: showToast
          }
        )
      ] })
    ] }),
    dispatchPickerBatch && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
      if (e3.target === e3.currentTarget) setDispatchPickerBatch(null);
    }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "500px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u9009\u62E9\u63A5\u6536\u8BBE\u5907", children: [
      /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u53D1\u9001\u6587\u4EF6\u5230\u5DF2\u6CE8\u518C\u8BBE\u5907" }),
          /* @__PURE__ */ a3("div", { class: "home-sub", children: dispatchPickerBatch.files.length === 1 ? `${dispatchPickerBatch.label} \xB7 ${formatBytes(dispatchPickerBatch.files[0].sizeBytes)}` : `${dispatchPickerBatch.label}\uFF08\u5171 ${dispatchPickerBatch.files.length} \u4E2A\u6587\u4EF6 \xB7 ${formatBytes(dispatchPickerBatch.files.reduce((acc, f4) => acc + f4.sizeBytes, 0))}\uFF09` })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setDispatchPickerBatch(null), children: "\u2715" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "dash-device-list", style: { marginTop: 0 }, children: meshDevices.length === 0 ? /* @__PURE__ */ a3("div", { class: "empty-box", children: "\u6682\u65E0\u53EF\u7528\u4E92\u8054\u8BBE\u5907\uFF0C\u8BF7\u5148\u540C\u6B65\u6216\u7ED1\u5B9A\u8BBE\u5907" }) : meshDevices.map((dev) => /* @__PURE__ */ a3("div", { class: "dash-device-row", children: [
        /* @__PURE__ */ a3("div", { class: "dash-dev-left", children: [
          /* @__PURE__ */ a3("span", { class: `status-dot ${dev.online ? "dot-ok" : "dot-idle"}` }),
          /* @__PURE__ */ a3("div", { children: [
            /* @__PURE__ */ a3("div", { class: "cell-primary", children: [
              dev.name,
              dev.isDefaultTarget && /* @__PURE__ */ a3("span", { class: "default-chip", children: "\u9ED8\u8BA4\u5B58\u5165" }),
              dev.isCurrentDevice && /* @__PURE__ */ a3("span", { class: "current-chip", style: { marginLeft: "6px" }, children: "\u672C\u673A" })
            ] }),
            /* @__PURE__ */ a3("div", { class: "cell-sub", children: [
              deviceKindLabel4(dev.kind),
              " \xB7 ",
              dev.lastSeenAt
            ] })
          ] })
        ] }),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: "btn-primary-sm",
            disabled: Boolean(dispatchingHash),
            onClick: () => {
              if (dispatchPickerBatch.files.length === 1) {
                void handleDispatchFile(dispatchPickerBatch.files[0], dev.nodeId, dev.name);
              } else {
                void handleDispatchBatch(dispatchPickerBatch.files, dev.nodeId, dev.name);
              }
            },
            children: dispatchingHash ? "\u4E0B\u53D1\u4E2D\u2026" : dispatchPickerBatch.files.length === 1 ? "\u53D1\u9001" : `\u6279\u91CF\u53D1\u9001 (${dispatchPickerBatch.files.length})`
          }
        )
      ] }, dev.nodeId)) })
    ] }) }),
    addDeviceOpen && /* @__PURE__ */ a3("div", { class: "modal-backdrop", onClick: (e3) => {
      if (e3.target === e3.currentTarget) setAddDeviceOpen(false);
    }, children: /* @__PURE__ */ a3("div", { class: "home-modal", style: { maxWidth: "620px" }, role: "dialog", "aria-modal": "true", "aria-label": "\u7ED1\u5B9A\u65B0\u8BBE\u5907", children: [
      /* @__PURE__ */ a3("div", { class: "home-modal-head", children: [
        /* @__PURE__ */ a3("div", { children: [
          /* @__PURE__ */ a3("h2", { class: "home-title", style: { fontSize: "16px" }, children: "\u7ED1\u5B9A\u5F53\u524D\u8BBE\u5907\u52A0\u5165\u4E92\u8054" }),
          /* @__PURE__ */ a3("div", { class: "home-sub", children: "\u652F\u6301\u8D26\u53F7\u4E00\u952E\u6CE8\u518C\u672C\u673A\uFF0C\u6216\u5BFC\u5165\u5DF2\u6709\u8BBE\u5907\u51ED\u8BC1" })
        ] }),
        /* @__PURE__ */ a3("button", { type: "button", class: "modal-close-btn", onClick: () => setAddDeviceOpen(false), children: "\u2715" })
      ] }),
      /* @__PURE__ */ a3("div", { class: "segmented-tabs", children: [
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `seg-btn ${onboardTab === "account" ? "is-active" : ""}`,
            onClick: () => setOnboardTab("account"),
            children: "\u8D26\u53F7\u767B\u5F55\u4E00\u952E\u6CE8\u518C\u672C\u673A"
          }
        ),
        /* @__PURE__ */ a3(
          "button",
          {
            type: "button",
            class: `seg-btn ${onboardTab === "bundle" ? "is-active" : ""}`,
            onClick: () => setOnboardTab("bundle"),
            children: "\u5BFC\u5165\u51ED\u8BC1\u5305 / \u624B\u52A8\u7ED1\u5B9A"
          }
        )
      ] }),
      onboardTab === "account" ? /* @__PURE__ */ a3("div", { class: "form-card", children: [
        /* @__PURE__ */ a3("div", { class: "form-grid-2", children: [
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u670D\u52A1\u5730\u5740" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", value: acctControlUrl, onInput: (e3) => setAcctControlUrl(e3.target.value) })
          ] }),
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u8BBE\u5907\u540D\u79F0" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", value: acctDeviceName, onInput: (e3) => setAcctDeviceName(e3.target.value) })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "form-grid-2", children: [
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u8D26\u53F7" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", value: acctUser, onInput: (e3) => setAcctUser(e3.target.value) })
          ] }),
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u5BC6\u7801" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", type: "password", value: acctPass, onInput: (e3) => setAcctPass(e3.target.value) })
          ] })
        ] }),
        /* @__PURE__ */ a3("div", { class: "form-actions", children: [
          /* @__PURE__ */ a3("button", { type: "button", class: "btn-ghost", onClick: () => setAddDeviceOpen(false), children: "\u53D6\u6D88" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "btn-primary", disabled: busy, onClick: () => void handleAccountRegister(), children: busy ? "\u63A5\u5165\u4E2D\u2026" : "\u4E00\u952E\u6CE8\u518C\u5E76\u52A0\u5165\u4E92\u8054" })
        ] })
      ] }) : /* @__PURE__ */ a3("div", { class: "form-card", children: [
        /* @__PURE__ */ a3("div", { class: "form-row-head", children: [
          /* @__PURE__ */ a3("span", { children: "\u7C98\u8D34 JSON \u51ED\u8BC1\u6216\u9009\u62E9\u6587\u4EF6" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "btn-ghost", onClick: () => void handleImportBundleFile(), children: "\u5BFC\u5165\u6587\u4EF6" })
        ] }),
        /* @__PURE__ */ a3(
          "textarea",
          {
            class: "ui-textarea",
            rows: 2,
            placeholder: '{"controlUrl":"https://v.fogidc.com","nodeId":"...","nodeToken":"..."}',
            value: bundleJson,
            onInput: (e3) => parseBundleText(e3.target.value)
          }
        ),
        /* @__PURE__ */ a3("div", { class: "form-grid-2", children: [
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u670D\u52A1\u5730\u5740" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", value: controlUrl, onInput: (e3) => setControlUrl(e3.target.value) })
          ] }),
          /* @__PURE__ */ a3("label", { class: "field", children: [
            /* @__PURE__ */ a3("span", { children: "\u8BBE\u5907 ID" }),
            /* @__PURE__ */ a3("input", { class: "ui-input", value: nodeId, onInput: (e3) => setNodeId(e3.target.value) })
          ] })
        ] }),
        /* @__PURE__ */ a3("label", { class: "field", children: [
          /* @__PURE__ */ a3("span", { children: "\u8BBF\u95EE\u4EE4\u724C" }),
          /* @__PURE__ */ a3("input", { class: "ui-input", type: "password", value: nodeToken, onInput: (e3) => setNodeToken(e3.target.value) })
        ] }),
        /* @__PURE__ */ a3("div", { class: "form-actions", children: [
          /* @__PURE__ */ a3("button", { type: "button", class: "btn-ghost", onClick: () => setAddDeviceOpen(false), children: "\u53D6\u6D88" }),
          /* @__PURE__ */ a3("button", { type: "button", class: "btn-primary", disabled: busy, onClick: () => void handleBindBundle(), children: busy ? "\u9A8C\u8BC1\u4E2D\u2026" : "\u9A8C\u8BC1\u5E76\u7ED1\u5B9A" })
        ] })
      ] })
    ] }) }),
    nativeDragState && /* @__PURE__ */ a3("div", { class: "dv-drop-overlay", style: { zIndex: 9999 }, children: /* @__PURE__ */ a3("div", { class: "dv-drop-card", children: [
      /* @__PURE__ */ a3("div", { class: "dv-drop-icon", children: "\u2191" }),
      /* @__PURE__ */ a3("div", { class: "dv-drop-title", children: [
        "\u677E\u5F00\u9F20\u6807\uFF0C\u7ACB\u5373\u9AD8\u901F\u4E0A\u4F20",
        nativeDragState.count > 0 ? ` ${nativeDragState.count} \u9879` : "",
        "\u81F3",
        " ",
        tab === "drive" ? (meshDevices.find((d3) => d3.nodeId === sendTargetDevice) ?? defaultTargetDevice).name : defaultTargetDevice.name,
        tab === "nas" && currentNasPath ? ` / ${currentNasPath}` : tab === "drive" && currentDriveFolder.name ? ` / ${currentDriveFolder.name}` : ""
      ] }),
      /* @__PURE__ */ a3("div", { class: "dv-drop-sub", children: "\u652F\u6301\u76F4\u63A5\u62D6\u5165\u5355\u4E2A/\u591A\u4E2A\u6587\u4EF6\u6216\u6574\u4E2A\u6587\u4EF6\u5939 \xB7 \u591A\u901A\u9053\u5E76\u53D1 + SHA-256 \u5B8C\u6574\u6821\u9A8C\u5E76\u4FDD\u7559\u539F\u6587\u4EF6\u540D" })
    ] }) })
  ] });
}

// src/desktop/renderer/main.tsx
var root = document.getElementById("root");
if (root) {
  Q(/* @__PURE__ */ a3(DesktopApp, {}), root);
}
