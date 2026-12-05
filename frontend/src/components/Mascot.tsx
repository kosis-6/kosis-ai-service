import large from "../assets/like-snake-mascot-480.webp";
import medium from "../assets/like-snake-mascot-240.webp";
import small from "../assets/like-snake-mascot-96.webp";
import face from "../assets/like-snake-mascot-face-96.webp";

const SET = `${small} 75w, ${medium} 186w, ${large} 373w`;

const SIZES = { welcome: "96px", story: "172px" } as const;

type Props = { place: keyof typeof SIZES; className?: string; label?: string };

export function Mascot({ place, className = "", label }: Props) {
  return (
    <img
      className={`mascot ${className}`.trim()}
      src={medium}
      srcSet={SET}
      sizes={SIZES[place]}
      width={885}
      height={1140}
      alt={label ?? ""}
      decoding="async"
      draggable={false}
    />
  );
}

export function MascotFace() {
  return <img className="mascot-face" src={face} width={96} height={96} alt="" decoding="async" draggable={false} />;
}
