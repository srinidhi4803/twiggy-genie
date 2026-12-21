import argparse
import logging
import time

from sqlalchemy.exc import SQLAlchemyError

from backend.db import get_session_factory
from backend.orders.lifecycle import advance_due_orders

logger = logging.getLogger("twiggy.order_worker")


def process_batch(batch_size: int):
    with get_session_factory().begin() as session:
        result = advance_due_orders(
            session,
            batch_size=batch_size,
        )

    if result["transitions_applied"]:
        logger.info(
            "Processed %s orders; applied %s transitions",
            result["orders_processed"],
            result["transitions_applied"],
        )

    return result


def main():
    parser = argparse.ArgumentParser(description="Persistent Twiggy order lifecycle worker")

    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=float, default=1.0)
    parser.add_argument("--batch-size", type=int, default=100)

    args = parser.parse_args()

    if not 0.2 <= args.interval <= 60:
        parser.error("Interval must be between 0.2 and 60 seconds")

    if not 1 <= args.batch_size <= 500:
        parser.error("Batch size must be between 1 and 500")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    logger.info("Order lifecycle worker started")

    try:
        while True:
            try:
                result = process_batch(args.batch_size)

                if args.once:
                    print(result)
                    return

            except SQLAlchemyError:
                logger.error("Database operation failed")

                if args.once:
                    raise SystemExit(1) from None

            time.sleep(args.interval)

    except KeyboardInterrupt:
        logger.info("Order lifecycle worker stopped")


if __name__ == "__main__":
    main()
