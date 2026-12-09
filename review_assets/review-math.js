for (const block of document.querySelectorAll('[data-math]')) {
    try {
        window.katex.render(block.querySelector('code').textContent, block.firstElementChild, {
            displayMode: true, output: 'mathml', trust: false, strict: 'error',
            maxSize: 20, maxExpand: 100, throwOnError: true,
        });
    } catch {
        // The exact LaTeX and explanation are already visible in the page.
    }
}
