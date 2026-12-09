"use client";

import { useEffect, useRef, useState } from "react";
import { SkeletonCard } from "../../components/LoadingSkeleton";
import { API_BASE } from "../../lib/api";

const catalogPrice = new Intl.NumberFormat("en-IN", {
  style: "currency",
  currency: "INR",
  minimumFractionDigits: 0,
});

function ProductCard({ product }) {
  const stock = product.stock == null ? null : Number(product.stock);
  const inStock = Number.isFinite(stock) ? stock > 0 : product.in_stock;
  const price = product.price == null ? null : Number(product.price);

  return (
    <article className="glass-card flex min-w-0 flex-col gap-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs font-medium">
        <span className="capitalize text-[var(--text-secondary)]">{product.category?.replaceAll("_", " ")}</span>
        <span className={inStock === true ? "text-emerald-400" : "text-[var(--text-muted)]"}>
          {inStock === true ? (Number.isFinite(stock) ? `${stock} in stock` : "In stock") :
            inStock === false ? "Out of stock" : "Stock unavailable"}
        </span>
      </div>
      <div className="flex-1">
        <h2 className="break-words font-semibold">{product.name}</h2>
        {product.description && <p className="mt-2 text-sm leading-relaxed text-[var(--text-secondary)]">{product.description}</p>}
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-t border-[var(--border)] pt-4">
        <span className="text-xl font-semibold tabular-nums">{Number.isFinite(price) ? catalogPrice.format(price) : "Price unavailable"}</span>
        <span className="text-xs text-[var(--text-muted)]">{product.sku || `ID ${product.id}`}</span>
      </div>
    </article>
  );
}

export default function ProductsPage() {
  const [search, setSearch] = useState("");
  const [result, setResult] = useState({ status: "idle" });
  const searchRequest = useRef(null);
  const searchInput = useRef(null);

  useEffect(() => () => searchRequest.current?.abort(), []);

  async function searchProducts(query) {
    searchRequest.current?.abort();
    if (!query) {
      setResult({ status: "idle" });
      return;
    }

    const request = new AbortController();
    searchRequest.current = request;
    setResult({ status: "loading", query });

    try {
      const response = await fetch(`${API_BASE}/api/v1/products/search?q=${encodeURIComponent(query)}`, {
        signal: request.signal,
        cache: "no-store",
      });
      const data = await response.json();
      // The deployed endpoint represents a search miss as a 400 with this detail.
      const noMatch = response.status === 400 && typeof data?.detail === "string" &&
        data.detail.startsWith("No products found matching ");
      const products = noMatch ? [] : Array.isArray(data) ? data : data?.value;
      if ((!response.ok && !noMatch) || !Array.isArray(products)) throw new Error("Product search failed.");
      if (!request.signal.aborted) setResult({ status: "ready", query, products });
    } catch {
      if (!request.signal.aborted) setResult({ status: "error", query });
    }
  }

  function clearSearch() {
    setSearch("");
    void searchProducts("");
    searchInput.current?.focus();
  }

  return (
    <div className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6 lg:p-8">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">Product catalog</h1>
          <p className="mt-1 text-sm text-[var(--text-muted)]">Check pricing and stock while helping customers.</p>
        </div>
        <form role="search" aria-label="Product catalog" onSubmit={(event) => { event.preventDefault(); void searchProducts(search.trim()); }}
          className="w-full space-y-1.5 sm:w-auto">
          <label htmlFor="product-search" className="text-sm font-medium">Product name</label>
          <div className="flex flex-wrap gap-2">
            <input id="product-search" ref={searchInput} type="search" value={search}
              onChange={(event) => setSearch(event.target.value)} placeholder="Search products..."
              className="min-h-10 min-w-0 flex-1 rounded-lg border border-[var(--border)] bg-[var(--bg-input)] px-3 text-base sm:w-56 sm:text-sm" />
            <button type="submit" className="btn-glow min-h-10 px-4 text-sm">Search</button>
            {search && <button type="button" onClick={clearSearch} className="btn-secondary min-h-10 px-3 text-sm">Clear</button>}
          </div>
        </form>
      </header>

      {result.status === "idle" && (
        <section className="glass-card p-6">
          <h2 className="font-semibold">Find a product</h2>
          <p className="mt-1 text-sm text-[var(--text-muted)]">Enter all or part of a product name to see its price and availability.</p>
        </section>
      )}
      {result.status === "loading" && (
        <>
          <p role="status" className="sr-only">Searching the catalog</p>
          <div aria-hidden="true" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {[0, 1, 2].map((card) => <SkeletonCard key={card} />)}
          </div>
        </>
      )}
      {result.status === "error" && (
        <div className="glass-card space-y-3 p-6">
          <p role="alert" className="text-sm text-red-300">Could not search the catalog. Please try again.</p>
          <button type="button" className="btn-secondary px-4 py-2 text-sm" onClick={() => searchProducts(result.query)}>Retry search</button>
        </div>
      )}
      {result.status === "ready" && (
        result.products.length ? (
          <>
            <p role="status" className="text-sm text-[var(--text-muted)]">
              {result.products.length} {result.products.length === 1 ? "result" : "results"} for “{result.query}”
            </p>
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {result.products.map((product) => <ProductCard key={product.id ?? product.sku ?? product.name} product={product} />)}
            </div>
          </>
        ) : (
          <p role="status" className="glass-card break-words p-6 text-sm text-[var(--text-muted)]">
            No products match “{result.query}”. Try a shorter name.
          </p>
        )
      )}
    </div>
  );
}
