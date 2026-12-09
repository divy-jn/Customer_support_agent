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
    <article className="ui-panel flex min-w-0 flex-col">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 sm:px-5 sm:pt-5">
        <span className="capitalize text-xs font-medium text-[var(--text-quiet)]">{product.category?.replaceAll("_", " ")}</span>
        <span className={inStock === true ? "ui-status ui-status-success" : "ui-status"}>
          {inStock === true ? (Number.isFinite(stock) ? `${stock} in stock` : "In stock") :
            inStock === false ? "Out of stock" : "Stock unavailable"}
        </span>
      </div>
      <div className="flex-1 px-4 py-3 sm:px-5">
        <h2 className="break-words font-semibold">{product.name}</h2>
        {product.description && <p className="mt-1.5 text-sm leading-relaxed text-[var(--text-secondary)]">{product.description}</p>}
      </div>
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-t border-[var(--border-subtle)] px-4 py-3 sm:px-5">
        <span className="text-xl font-semibold tracking-tight tabular-nums">{Number.isFinite(price) ? catalogPrice.format(price) : "Price unavailable"}</span>
        <span className="break-all text-xs text-[var(--text-quiet)]">{product.sku || `ID ${product.id}`}</span>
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
          <p className="mt-1 text-sm text-[var(--text-quiet)]">Check pricing and stock while helping customers.</p>
        </div>
        <form role="search" aria-label="Product catalog" onSubmit={(event) => { event.preventDefault(); void searchProducts(search.trim()); }}
          className="w-full space-y-1.5 sm:w-auto">
          <label htmlFor="product-search" className="text-sm font-medium">Product name</label>
          <div className="flex flex-wrap gap-2">
            <input id="product-search" ref={searchInput} type="search" value={search}
              onChange={(event) => setSearch(event.target.value)} placeholder="Search products..."
              className="ui-input min-w-0 flex-1 sm:w-56" />
            <button type="submit" className="ui-button ui-button-primary min-h-9 px-3 text-sm">Search</button>
            {search && <button type="button" onClick={clearSearch} className="ui-button ui-button-ghost min-h-9 px-3 text-sm">Clear</button>}
          </div>
        </form>
      </header>

      {result.status === "idle" && (
        <section className="ui-panel px-4 py-8 sm:px-5">
          <h2 className="font-semibold">Find a product</h2>
          <p className="mt-1 text-sm text-[var(--text-quiet)]">Enter all or part of a product name to see its price and availability.</p>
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
        <div className="ui-panel space-y-3 p-4 sm:p-5">
          <p role="alert" className="rounded-lg border border-[var(--status-danger-border)] bg-[var(--status-danger-bg)] px-3 py-2 text-sm text-[var(--status-danger-ink)]">Could not search the catalog. Please try again.</p>
          <button type="button" className="ui-button ui-button-secondary min-h-9 px-3 text-sm" onClick={() => searchProducts(result.query)}>Retry search</button>
        </div>
      )}
      {result.status === "ready" && (
        result.products.length ? (
          <>
            <p role="status" className="text-sm text-[var(--text-quiet)]">
              {result.products.length} {result.products.length === 1 ? "result" : "results"} for “{result.query}”
            </p>
            <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
              {result.products.map((product) => <ProductCard key={product.id ?? product.sku ?? product.name} product={product} />)}
            </div>
          </>
        ) : (
          <p role="status" className="ui-panel break-words px-4 py-8 text-sm text-[var(--text-quiet)] sm:px-5">
            No products match “{result.query}”. Try a shorter name.
          </p>
        )
      )}
    </div>
  );
}
