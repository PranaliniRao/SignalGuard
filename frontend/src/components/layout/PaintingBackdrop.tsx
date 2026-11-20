import { useEffect, useRef, useState } from 'react'
import footbridge1280 from '../../assets/backgrounds/japanese-footbridge-1280.webp'
import footbridge2560 from '../../assets/backgrounds/japanese-footbridge-2560.webp'
import footbridgeFallback from '../../assets/backgrounds/japanese-footbridge-1920.jpg'

/**
 * Shared, fixed background: Claude Monet, "The Japanese Footbridge" (1899).
 *
 * Rendered once at the app root (ThemeProvider) so every route shares it.
 * Layout, positioning and the forest overlay live in globals.css
 * (`.painting-backdrop`) and are tuned through tokens in tokens.css.
 * It is decorative: aria-hidden, non-interactive, and content sits above it.
 *
 * The painting fades in once it is fully decoded, so the large image never
 * pops in mid-paint; until then the deep-forest fallback colour shows.
 */
export function PaintingBackdrop() {
  const imageRef = useRef<HTMLImageElement>(null)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    const image = imageRef.current
    if (!image) return
    let cancelled = false
    const show = () => { if (!cancelled) setLoaded(true) }
    if (typeof image.decode === 'function') image.decode().then(show, show)
    else if (image.complete) show()
    return () => { cancelled = true }
  }, [])

  return (
    <div className="painting-backdrop" aria-hidden="true" data-testid="painting-backdrop" data-loaded={loaded}>
      <picture>
        <source type="image/webp" srcSet={`${footbridge1280} 1280w, ${footbridge2560} 2560w`} sizes="100vw" />
        <img ref={imageRef} src={footbridgeFallback} alt="" width={1920} height={1548} decoding="async" fetchPriority="high" draggable={false} onLoad={() => setLoaded(true)} />
      </picture>
    </div>
  )
}
