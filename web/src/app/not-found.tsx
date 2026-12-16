import Link from "next/link";

export default function NotFound() {
  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-semibold">There is nothing at this address</h1>
      <Link className="link" href="/investigations">
        See your investigations
      </Link>
    </div>
  );
}
