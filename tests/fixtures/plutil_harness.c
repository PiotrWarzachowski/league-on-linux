/* Host harness for the plain-C core of Darling's plutil (src/tools/plutil.c
 * in patches/darling.patch). tests/test_plutil_tool.py pastes the core
 * between the BEGIN/END plutil-core markers above this file and builds it
 * with the host compiler. CoreFoundation is not available on the host, so
 * the property list hooks below stand in for it:
 *
 * - a "property list" is a file that starts with "#plist\n" followed by a
 *   JSON fragment; anything else fails like CoreFoundation's parser does;
 * - writing XML or binary prints "#plist-out\n" and the -p text.
 *
 * "--unit" prints formatter results for values built here (dates, data,
 * 4-byte reals), each followed by a "<<END>>" line. Any other arguments run
 * plutil itself. */

static int plist_decode(const char *bytes, size_t len, struct pv **out, enum plu_fmt *format,
			char **error)
{
	if (len >= 7 && !memcmp(bytes, "#plist\n", 7))
	{
		*format = FMT_XML;
		*out = json_parse(bytes + 7, len - 7, 1, error);
		return *out ? 0 : -1;
	}
	*error = len ? xprintf("Unexpected character %c at line 1", bytes[0])
		: xstrdup("Cannot parse a NULL or zero-length data");
	return -1;
}

static int plist_encode(const struct pv *v, enum plu_fmt format, struct buf *out, char **error)
{
	(void)error;
	buf_puts(out, format == FMT_BINARY ? "#bplist-out\n" : "#plist-out\n");
	print_value(out, v, 0);
	buf_putc(out, '\n');
	return 0;
}

static long long since_2001(int y, int m, int d, int hh, int mm, int ss)
{
	return days_from_civil(y, (unsigned)m, (unsigned)d) * 86400 + hh * 3600 + mm * 60 + ss
		- SECONDS_1970_TO_2001;
}

static struct pv *S(const char *s) { return pv_string(s); }
static struct pv *I(long long i) { return pv_int(i); }
static struct pv *R(double d) { return pv_real(d); }
static struct pv *B(int b) { return pv_bool(b); }
static struct pv *D(long long t) { return pv_date((double)t); }

static struct pv *F(float f)
{
	struct pv *v = pv_real(f);
	v->is_float32 = 1;
	return v;
}

static struct pv *U(unsigned long long u)
{
	struct pv *v = pv_int((long long)u);
	v->is_unsigned = 1;
	return v;
}

static struct pv *X(const char *hex)
{
	unsigned char bytes[256];
	size_t n = 0;

	for (; hex[0] && hex[1]; hex += 2)
	{
		unsigned b;
		sscanf(hex, "%2x", &b);
		bytes[n++] = (unsigned char)b;
	}
	return pv_bytes(PV_DATA, bytes, n);
}

static struct pv *A(int n, ...)
{
	struct pv *v = pv_new(PV_ARRAY);
	va_list ap;
	int i;

	va_start(ap, n);
	for (i = 0; i < n; i++)
		pv_array_append(v, va_arg(ap, struct pv *));
	va_end(ap);
	return v;
}

static struct pv *M(int n, ...)
{
	struct pv *v = pv_new(PV_DICT);
	va_list ap;
	int i;

	va_start(ap, n);
	for (i = 0; i < n; i++)
	{
		struct pv *k = va_arg(ap, struct pv *);
		pv_dict_set(v, k, va_arg(ap, struct pv *));
	}
	va_end(ap);
	return v;
}

static void end(struct buf *b)
{
	fwrite(b->p ? b->p : "", 1, b->len, stdout);
	fputs("\n<<END>>\n", stdout);
	free(b->p);
	b->p = NULL;
	b->len = b->cap = 0;
}

static int unit(void)
{
	struct buf b = { 0 };
	struct pv *a, *j, *dd, *dt, *f32, *raw, *uni, *arr;
	char *s;

	/* a.plist: -p, measured on macOS 15.5. */
	a = M(11, S("zeta"), S("last"), S("Alpha"), S("he said \"hi\" \\ back/slash"),
	      S("arr"), A(9, I(1), S("two"), R(0.1), R(3), R(-14.899993896484375), B(1), B(0), A(0), M(0)),
	      S("date"), D(since_2001(2026, 12, 1, 10, 0, 0)), S("data"), X("01020304"),
	      S("longdata"), X("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"),
	      S("dict"), M(3, S("inner"), I(-5), S("empty"), M(0), S("uni"), S("za\xc5\xbc\xc3\xb3\xc5\x82\xc4\x87 \xe2\x80\x9cq\xe2\x80\x9d")),
	      S("big"), I(9223372036854775807LL), S("third"), R(0.33333333333333331),
	      S("dot.key"), S("dotted"), S("nl"), S("a\nb\tc"));
	print_value(&b, a, 0);
	end(&b);

	/* j.plist: -p, JSON (-r), Swift and Obj-C. */
	j = M(5, S("zeta"), S("a/b \"q\" \\ \xc3\xa9\t\n"),
	      S("b"), A(7, I(1), R(0.1), R(3), R(1e30), B(1), A(0), M(0)),
	      S("c"), M(0), S("d"), R(-0.5), S("uni"), S("\xe2\x80\x9cx\xe2\x80\x9d \xf0\x9f\x98\x80"));
	print_value(&b, j, 0);
	end(&b);
	json_write(&b, j, 1, 0);
	end(&b);
	swift_write(&b, j, "j.plist", "j");
	end(&b);
	objc_write(&b, j, "j.plist", "j");
	end(&b);

	/* dd.plist: dates and data in Swift; Obj-C cannot represent them. */
	dd = M(3, S("dt"), D(since_2001(2026, 12, 1, 10, 0, 0)), S("da"),
	       X("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"),
	       S("arr"), A(2, D(since_2001(2026, 12, 1, 10, 0, 0)), X("0102")));
	swift_write(&b, dd, "dd.plist", "dd");
	end(&b);
	printf("%d %d %d\n<<END>>\n", pv_contains(dd, OBJC_UNREPRESENTABLE), json_valid(dd, 1),
	       json_valid(j, 1));

	/* dt.plist: special reals and an old date. */
	dt = M(5, S("d"), D(since_2001(2026, 12, 1, 10, 0, 0)), S("old"), D(since_2001(1900, 1, 1, 0, 0, 0)),
	       S("r"), R(-0.0), S("n"), R(__builtin_nan("")),
	       S("inf"), R(__builtin_inf()));
	print_value(&b, dt, 0);
	end(&b);
	raw_write(&b, pv_dict_get(dt, "old"));
	end(&b);

	/* A 4-byte binary real and an unsigned 64-bit integer. */
	f32 = M(2, S("f"), F(0.97924268f), S("u"), U(18446744073709551615ULL));
	print_value(&b, f32, 0);
	end(&b);
	json_write(&b, f32, 0, 0);
	end(&b);
	raw_write(&b, pv_dict_get(f32, "f"));
	end(&b);

	/* -extract keypath raw for every type. */
	raw = A(10, S("hello"), I(42), R(1.5), B(1), B(0), D(since_2001(2026, 12, 1, 10, 0, 0)),
		X("01020304"), A(2, S("x"), S("y")), M(3, S("z"), I(1), S("B"), I(2), S("a"), I(3)),
		R(1e16));
	for (size_t i = 0; i < raw->count; i++)
	{
		raw_write(&b, raw->items[i]);
		end(&b);
	}

	/* Foundation descriptions in -insert's "already exists" message. */
	uni = A(10, S("za\xc5\xbc\xc3\xb3\xc5\x82\xc4\x87 \xe2\x80\x9cq\xe2\x80\x9d"), S("a b"), S("a_b"),
		R(0.5), I(3), B(1), D(since_2001(2026, 12, 1, 10, 0, 0)), M(1, S("x y"), S("1")), A(0), S("x"));
	s = describe(uni);
	buf_puts(&b, s);
	free(s);
	end(&b);
	arr = A(4, S("first"), S("x"), S("y"), S("appended"));
	s = keypath_set(arr, "9", S("far"), 0, 0);
	buf_puts(&b, s);
	free(s);
	end(&b);
	return 0;
}

int main(int argc, char **argv)
{
	if (argc == 2 && !strcmp(argv[1], "--unit"))
		return unit();
	return plutil_main(argc, argv);
}
